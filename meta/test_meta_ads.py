"""離線檢查：不連線、不需要權杖。用假的 Meta 回覆把整個流程跑一遍。

執行：python3 -m unittest test_meta_ads -v
"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import meta_ads as m

HERE = Path(__file__).resolve().parent
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class FakeMeta:
    """記憶體裡的假 Meta：記下每一個請求，建立的東西存起來供讀回。"""

    def __init__(self, cfg):
        self.cfg, self.log, self.store, self.n = cfg, [], {}, 1000
        self.reject = None        # 讓某一項只驗證失敗，例如 "adcreatives"
        self.fail_write = None    # 第幾次寫入時斷線
        self.writes = 0
        self.existing = []        # 帳戶裡原本就有的活動名稱

    def handle(self, method, url, body):
        parts = urlsplit(url)
        path = parts.path.split("/", 2)[2]
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if method == "GET":
            self.log.append(("GET", path, None))
            return self.read(path, query)
        post = {}
        for k, v in parse_qs(body.decode(), keep_blank_values=True).items():
            try:
                post[k] = json.loads(v[0])
            except ValueError:
                post[k] = v[0]
        edge = path.split("/")[1]
        validating = "execution_options" in post
        self.log.append(("VALIDATE" if validating else "WRITE", edge, post))
        if validating:
            if self.reject == edge:
                return {"error": {"code": 100, "error_subcode": 1885183, "message": "x"}}
            return {"success": True}
        self.writes += 1
        if self.writes == self.fail_write:
            raise TimeoutError
        if edge == "adimages":
            return {"images": {"f": {"hash": format(self.writes, "032x")}}}
        self.n += 1
        self.store[str(self.n)] = (edge, post)
        return {"id": str(self.n)}

    def read(self, path, query):
        cfg = self.cfg
        if path == "me/adaccounts":
            return {"data": [{"id": "act_1", "name": cfg["account"]["name"],
                              "currency": cfg["account"]["currency"],
                              "timezone_name": cfg["account"]["time_zone"]}]}
        if path == "me/accounts":
            return {"data": [{"id": "2", "name": cfg["page_name"]}]}
        if path == "act_1/campaigns":
            return {"data": [{"name": n} for n in self.existing]}
        if path == "2":
            return {"instagram_business_account": {"id": "3", "username": cfg["instagram_username"]}}
        if path == "search":
            return {"data": [dict(country_code=cfg["adset"]["country"], type="region", name=r["name"], key=r["key"])
                             for r in cfg["adset"].get("exclude_regions", [])]}
        if path == "act_1/adsets":
            return {"data": [{"updated_time": "2026-12-01T00:00:00+0800",
                              "regional_regulation_identities": dict(zip(m.TW_ROLES, ("11", "12")))}]}
        if path.endswith("/insights"):
            return {"data": []}
        edge, post = self.store[path]
        row = dict(post, account_id="1")
        if "status" in post:
            row["effective_status"] = post["status"]
        for key in ("campaign_id", "adset_id", "lifetime_budget"):
            if key in row:
                row[key] = str(row[key])
        if edge == "ads":
            row["campaign_id"] = str(self.store[row["adset_id"]][1]["campaign_id"])
            row["creative"] = {"id": str(post["creative"]["creative_id"])}
        return row


class Connection:
    server = None

    def __init__(self, host, timeout=None):
        assert host == "graph.facebook.com"

    def request(self, method, url, body, headers):
        assert headers["Authorization"] == "Bearer dummy" and "access_token" not in url
        self.result = Connection.server.handle(method, url, body)

    def getresponse(self):
        result = self.result
        class Response:
            status = 200
            def read(self):
                return json.dumps(result).encode()
        return Response()

    def close(self):
        pass


class Flow(unittest.TestCase):
    country = "TW"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = json.loads((HERE / "campaign.example.json").read_text(encoding="utf8"))
        cfg["token_file"] = str(root / "token")
        (root / "token").write_text("dummy\n")
        (root / "images").mkdir()
        for i, name in enumerate(cfg["images"].values()):
            (root / name).write_bytes(PNG + bytes([i]))
        if self.country != "TW":
            cfg["adset"]["country"] = self.country
            cfg["adset"]["exclude_regions"] = []
        (root / "campaign.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf8")
        for name, value in (("ROOT", root), ("LEDGER", root / ".created.jsonl"), ("CONFIG", root / "campaign.json")):
            self.enterContext(patch.object(m, name, value))
        m.setup()
        self.server = Connection.server = FakeMeta(cfg)
        self.enterContext(patch("http.client.HTTPSConnection", Connection))
        self.out = StringIO()
        self.enterContext(redirect_stdout(self.out))

    def kinds(self):
        return [(kind, edge) for kind, edge, _ in self.server.log if kind != "GET"]

    def writes(self):
        return [(edge, post) for kind, edge, post in self.server.log if kind == "WRITE"]

    def test_dry_run_writes_nothing(self):
        m.run(m.Graph())
        self.assertEqual(self.kinds(), [("VALIDATE", "adsets")])
        self.assertFalse(m.LEDGER.exists())
        post = self.server.log[-1][2]
        self.assertEqual((post["status"], post["campaign_spec"]["status"]), ("PAUSED", "PAUSED"))

    def test_create_order_and_everything_paused(self):
        m.run(m.Graph(True))
        images = len(m.CFG["images"])
        self.assertEqual(self.kinds(),
            [("WRITE", "adimages")] * images + [("VALIDATE", "adcreatives")] * 2 + [("VALIDATE", "ads")] * 2 +
            [("WRITE", "campaigns"), ("WRITE", "adsets")] + [("WRITE", "adcreatives")] * 2 + [("WRITE", "ads")] * 2)
        for edge, post in self.writes():
            if edge in ("campaigns", "adsets", "ads"):
                self.assertEqual(post["status"], "PAUSED")
        self.assertEqual(json.loads(m.LEDGER.read_text().splitlines()[-1]), {"完成": True})
        before = len(self.server.log)
        with self.assertRaises(m.Stop):          # 第二次執行不會再建一檔
            m.run(m.Graph(True))
        self.assertEqual(len(self.server.log), before)

    def test_same_name_campaign_stops(self):
        self.server.existing = [m.CFG["campaign_name"]]
        with self.assertRaises(m.Stop):
            m.run(m.Graph(True))
        self.assertEqual(self.kinds(), [])

    def test_validation_failure_creates_nothing_then_resume(self):
        self.server.reject = "adcreatives"       # 例如應用程式還沒發佈
        with self.assertRaises(m.Stop):
            m.run(m.Graph(True))
        self.assertEqual({edge for edge, _ in self.writes()}, {"adimages"})
        self.server.reject = None
        uploads = len(self.writes())
        m.resume(m.Graph(True))
        self.assertEqual(len([1 for edge, _ in self.writes() if edge == "adimages"]), uploads)   # 不重傳圖片
        self.assertEqual([edge for edge, _ in self.writes()][uploads:],
                         ["campaigns", "adsets", "adcreatives", "adcreatives", "ads", "ads"])

    def test_resume_after_ad_validation_failure(self):
        self.server.reject = "ads"
        with self.assertRaises(m.Stop):
            m.run(m.Graph(True))
        self.server.reject = None
        m.resume(m.Graph(True))
        validated = [edge for kind, edge, _ in self.server.log if kind == "VALIDATE"]
        self.assertEqual(validated, ["adcreatives", "adcreatives", "ads", "ads", "ads"])   # 素材不用重驗
        self.assertEqual(json.loads(m.LEDGER.read_text().splitlines()[-1]), {"完成": True})

    def test_no_resume_once_creation_started(self):
        self.server.fail_write = len(m.CFG["images"]) + 2     # 活動建好、廣告組合送出時斷線
        with self.assertRaises(TimeoutError):
            m.run(m.Graph(True))
        before = len(self.server.log)
        for action in (m.run, m.resume):
            with self.assertRaises(m.Stop):
                action(m.Graph(True))
        self.assertEqual([k for k, _, _ in self.server.log[before:] if k != "GET"], [])

    def test_guard_blocks_unsafe_requests(self):
        g = m.Graph(True)
        g.account = "act_1"
        g.roles = dict(zip(m.TW_ROLES, ("11", "12")))
        good = m.adset(m.excluded_spec(), "9", roles=g.roles)
        bad = [("act_1/campaigns", dict(m.campaign(), status="ACTIVE")),          # 不是暫停
               ("act_2/campaigns", m.campaign()),                                 # 別的帳戶
               ("123", {"status": "PAUSED"}),                                     # 修改既有物件
               ("act_1/adsets", dict(good, targeting=dict(good["targeting"], geo_locations={"countries": ["US"]}))),
               ("act_1/ads", dict(name="x", status="PAUSED", adset_id="1", creative={}, bid_amount=5))]
        for path, data in bad:
            with self.assertRaises(m.Stop):
                g._request(path, {}, dict(data, execution_options=m.CHECK))
        self.assertEqual(self.kinds(), [])

    def test_create_needs_typed_confirmation(self):
        with patch("sys.argv", ["meta_ads.py", "--create"]), patch("sys.stdin", StringIO("可以建\n")):
            self.assertEqual(m.main(), 1)        # 不是真的終端機輸入就不收
        self.assertEqual(self.server.log, [])

    def test_verify_reads_back_and_catches_changes(self):
        m.run(m.Graph(True))
        before = len(self.server.log)
        m.verify(m.Graph())
        self.assertTrue(all(kind == "GET" for kind, _, _ in self.server.log[before:]))
        self.assertIn("讀回核對完成", self.out.getvalue())
        adset_id = next(k for k, (edge, _) in self.server.store.items() if edge == "adsets")
        self.server.store[adset_id][1]["lifetime_budget"] = 999999
        with self.assertRaises(m.Stop):
            m.verify(m.Graph())
        self.server.store[adset_id][1]["status"] = "ACTIVE"
        with self.assertRaises(m.Stop):
            m.verify(m.Graph())


class FlowOutsideTaiwan(Flow):
    """台灣以外：不帶台灣的申報欄位。這條路只做過離線檢查，沒有對真的 Meta 跑過。"""
    country = "JP"

    def test_no_taiwan_fields(self):
        m.run(m.Graph(True))
        post = next(post for edge, post in self.writes() if edge == "adsets")
        self.assertNotIn("regional_regulated_categories", post)
        self.assertNotIn("excluded_geo_locations", post["targeting"])
        self.assertEqual(post["targeting"]["geo_locations"], {"countries": ["JP"]})


if __name__ == "__main__":
    unittest.main()
