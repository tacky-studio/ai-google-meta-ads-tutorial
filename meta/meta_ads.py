"""用 Meta Marketing API 建一檔「網站流量」廣告：先只驗證，輸入「可以建」才建，全部暫停。

所有設定都讀同資料夾的 campaign.json，程式裡沒有帳戶、粉專、文案或預算。
只用 Python 內建模組（3.11 以上）。不跟隨轉址、不自動重試、不用網址傳權杖，
也不印出 Meta 的原始回應。

用法：
  python3 meta_ads.py --preview     只在本機列出會送出的設定，不連線
  python3 meta_ads.py               唯讀核對帳戶，再請 Meta 只驗證廣告組合，不建立
  python3 meta_ads.py --create      建立（會請你在終端機輸入：可以建）
  python3 meta_ads.py --resume      圖片傳完後卡在驗證時，修好原因再從卡住的地方接著做
  python3 meta_ads.py --verify      唯讀：讀回剛建的活動，跟設定逐項比對，並查花費
"""
import base64
from datetime import datetime
from decimal import Decimal
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "campaign.json"
LEDGER = ROOT / ".created.jsonl"      # 每一步送出前、成功後都記一筆，斷線也知道做到哪
CHECK = ["validate_only"]
TW_ROLES = ("taiwan_universal_beneficiary", "taiwan_universal_payer")
CFG = {}
REQUIRED = ()                          # 建立前必須全部通過只驗證的項目，依設定檔的廣告產生


class Stop(Exception):
    pass


class Invalid(Stop):
    """任何驗證錯誤都立即停止。"""


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def one(rows, label):
    rows = list(rows)
    require(len(rows) == 1, label + "找不到或不只一個。")
    return rows[0]


def encode(params):
    return urlencode({k: v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                      for k, v in params.items()})


def setup(path=None):
    """讀設定檔並檢查格式。"""
    global CFG, REQUIRED
    path = Path(path or CONFIG)
    require(path.is_file(), "找不到 campaign.json，請先複製 campaign.example.json 再填入自己的內容。")
    cfg = json.loads(path.read_text(encoding="utf8"))
    ids = [a["id"] for a in cfg["ads"]]
    require(ids and len(set(ids)) == len(ids) and all(re.fullmatch(r"[A-Za-z0-9]{1,8}", i) for i in ids),
            "每則廣告要有不重複的代號（英數字，例如 A、B）。")
    require(re.fullmatch(r"v[0-9]+\.[0-9]+", cfg["api_version"]), "api_version 請寫成 v27.0 這種格式。")
    require(re.fullmatch(r"[A-Z]{2}", cfg["adset"]["country"]), "國家請填兩碼代號，例如 TW。")
    require(len(cfg["images"]) >= 2 and cfg["feed_image"] != cfg["story_image"]
            and {cfg["feed_image"], cfg["story_image"]} <= set(cfg["images"]),
            "feed_image 和 story_image 要對到 images 裡兩張不同的圖。")
    require(all(a["link_url"].startswith("https://") for a in cfg["ads"]), "連結請用 https:// 開頭。")
    require(isinstance(cfg["adset"]["lifetime_budget"], int) and cfg["adset"]["lifetime_budget"] > 0,
            "總預算請填正整數。")
    for key in ("start_time", "end_time"):
        datetime.fromisoformat(cfg["adset"][key])
    for r in cfg["adset"].get("exclude_regions", []):
        require(set(r) >= {"label", "name", "key"}, "排除地區要有 label、name、key 三欄。")
    CFG = cfg
    REQUIRED = tuple("素材 " + i for i in ids) + tuple("廣告 " + i for i in ids)


def taiwan():
    """投給台灣的廣告要申報受益人和出資者。"""
    return CFG["adset"]["country"] == "TW"


def excluded_spec():
    regions = CFG["adset"].get("exclude_regions", [])
    return {"regions": [{"key": str(r["key"])} for r in regions]} if regions else {}


def safe_failure(error):
    """把 Meta 的錯誤換成白話，只留錯誤代碼和欄位名稱，不印原始訊息。"""
    code = error.get("code")
    sub = error.get("error_subcode")
    msg = str(error).lower()
    if sub == 3858498:
        raise Stop("Meta 未接受台灣投放類別申報（3858498）。")
    if sub == 3858495:
        raise Stop("Meta 未接受台灣廣告主的驗證身分（3858495）。")
    if sub == 1885183:
        raise Stop("Meta 仍將來源應用程式判定為開發模式（1885183）。請先到開發者後台把應用程式發佈。")
    if sub == 2446386:
        raise Stop("Meta 無法使用這次指定的圖片（2446386）。")
    if "instagram" in msg or "ig_user" in msg or "ig account" in msg or "ig actor" in msg:
        if any(w in msg for w in ("cannot use", "not have access", "not associated", "not connected",
                                  "does not have", "can't use", "permission", "無權", "未連結", "無法使用")):
            raise Stop("Meta 表示廣告帳戶無法使用這個 IG，請本人確認兩者的連結及廣告權限。")
        raise Stop("Meta 回覆 IG 相關錯誤，未能確認這個身分可用。")
    if code in (10, 102, 190, 200, 294) or any(
            x in msg for x in ("permission", "login", "log in", "access token",
                               "consent", "terms of", "authorize", "登入", "授權", "條款")):
        raise Stop("Meta 要求處理登入、權限或條款（權杖過期也是這一類），請本人接手。")
    if code == 2:
        raise Stop("Meta 服務暫時異常（錯誤碼 2），未取得驗證結果，不自動重試。")
    fields = [k for k in ("campaign_spec", "campaign_id", "targeting", "geo_locations",
              "instagram_user_id", "image_hash", "adset_spec", "asset_feed_spec",
              "start_time", "end_time", "lifetime_budget", "regional_regulation",
              "beneficiary", "payer", "bid_strategy", "execution_options", "status",
              "objective", "adset_id", "creative_id", "advantage_audience") if k in msg]
    codes = "/".join(str(n) for n in (code, sub) if type(n) is int and 0 < n < 10000000)
    if code not in (100, 1487390) and not (type(code) is int and 1_000_000 <= code < 3_000_000):
        raise Stop("Meta 查詢失敗 " + codes)
    hints = {"image":"圖片", "hash":"素材識別碼", "invalid":"無效", "missing":"缺少",
             "not found":"找不到", "required":"必填", "does not exist":"不存在",
             "must be":"欄位限制", "not supported":"不支援", "budget":"預算", "placement":"版位",
             "validation":"驗證", "campaign":"活動", "ad set":"廣告組合", "creative":"素材",
             "too far":"排程太遠", "time":"時間", "taiwan":"台灣", "unavailable":"無法使用"}
    hints.update({"圖片":"圖片","圖像":"圖像","相片":"相片","連結":"連結","網址":"網址",
                  "版位":"版位","素材":"素材","廣告組合":"廣告組合","廣告活動":"活動",
                  "預算":"預算","受眾":"受眾","地點":"地點","台灣":"台灣","臺灣":"臺灣",
                  "出資者":"出資者","受益人":"受益人","驗證":"驗證","身分":"身分",
                  "開發模式":"開發模式","粉絲專頁":"粉絲專頁","權限":"權限",
                  "object_story_spec":"貼文設定","adlabels":"素材標籤","optimization_type":"素材最佳化",
                  "asset_customization_rules":"版位素材規則","page_id":"粉專","url":"網址",
                  "adset":"廣告組合","development mode":"開發模式"})
    fields.extend(v for k,v in hints.items() if k in msg)
    raise Invalid("Meta 未通過檢查 " + codes + " " + "、".join(dict.fromkeys(fields)))


def taiwan_roles(rows):
    """沿用帳戶裡最近更新、已經申報過的受益人和出資者，不自己猜。"""
    eligible = [(datetime.fromisoformat(r["updated_time"]), r["regional_regulation_identities"])
                for r in rows if r.get("regional_regulation_identities")]
    require(eligible, "帳戶裡找不到申報過受益人和出資者的廣告組合。請先到廣告管理員完成台灣的廣告主驗證。")
    latest = max(ts for ts, _ in eligible)
    data = one((info for ts, info in eligible if ts == latest), "最近更新的規範身分")
    require(all(re.fullmatch(r"[1-9][0-9]*", str(data.get(k, ""))) for k in TW_ROLES),
            "最新一組的台灣受益人或出資者資料不完整。")
    for role, label in zip(TW_ROLES, ("受益人", "出資者")):
        name = data.get(role + "_name")
        if isinstance(name, str) and re.fullmatch(r"[一-龥A-Za-z .（）()＆&・｜-]{1,90}", name):
            print(label, name)
    return {k:str(data[k]) for k in TW_ROLES}


class Graph:
    roles = None
    resuming = False
    read_seconds = 0.0
    create_seconds = 0.0
    validate_seconds = 0.0

    def __init__(self, create=False):
        self.create = create
        self.account = None
        self.journal = None
        self.passed = []
        self.stage = "讀取權杖"
        token = Path(CFG["token_file"]).expanduser()
        require(token.is_file(), "找不到權杖檔，請確認 token_file 的路徑。")
        self._key = token.read_text(encoding="utf8").strip()
        require(self._key and not re.search(r"\s", self._key), "權杖檔格式異常。")

    def _request(self, path, query, post=None):
        # 不跟隨轉址、不重試、不用網址傳權杖，也不輸出回應或原始例外。
        headers = {"Authorization": "Bearer " + self._key}
        body = None
        if post is not None:
            # 寫入只能送到「這個帳戶」的五種新增路徑，其他一律擋下（不能改、不能刪）。
            require(self.account and path in {self.account + "/" + e for e in
                    ("campaigns", "adsets", "adimages", "adcreatives", "ads")}
                    and not query, "禁止傳送至這個路徑。")
            edge = path.split("/")[1]
            require(not self.resuming or edge != "adimages", "接續模式禁止再上傳。")
            writing = self.create and self.journal is not None and "execution_options" not in post
            if writing and edge != "adimages":
                require(tuple(self.passed) == REQUIRED, "素材與廣告驗證未全部通過，禁止建立。")
            if taiwan() and (edge == "adsets" or "adset_spec" in post):
                require(self.roles and post.get("adset_spec", post).get("regional_regulation_identities")
                        == self.roles, "受益人與出資者必須沿用指定來源。")
            guard(edge, post, writing)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = encode(post).encode("ascii")
        conn = http.client.HTTPSConnection("graph.facebook.com", timeout=45)
        try:
            url = "/" + CFG["api_version"] + "/" + path + ("?" + encode(query) if query else "")
            conn.request("GET" if body is None else "POST", url, body, headers)
            r = conn.getresponse()
            require(not 300 <= r.status < 400, "連線轉址，請本人處理。")
            data = json.loads(r.read())
            if "error" in data:
                safe_failure(data["error"])
            require(r.status == 200 and isinstance(data, dict), "Meta 回應不符預期。")
            return data
        finally:
            conn.close()

    def rows(self, path, **query):
        seen = set()
        while True:
            data = self._request(path, dict(limit=100, **query))
            yield from data["data"]
            paging = data.get("paging", {})
            if not paging.get("next"):
                break
            cursor = paging.get("cursors", {}).get("after")
            require(cursor and cursor not in seen, "無法確認清單是否完整。")
            seen.add(cursor)
            query["after"] = cursor

    def find_account(self):
        """用完整名稱找廣告帳戶和粉專，必須剛好一筆，幣別和時區也要對。"""
        self.stage = "比對廣告帳戶"
        want = CFG["account"]
        acct = one((x for x in self.rows("me/adaccounts", fields="id,name,currency,timezone_name")
                    if x["name"] == want["name"]), "廣告帳戶")
        require(re.fullmatch(r"act_[0-9]+", acct["id"]) and acct["currency"] == want["currency"]
                and acct["timezone_name"] == want["time_zone"], "帳戶、幣別或時區不符。")
        self.account = acct["id"]
        print(want["name"], "·", want["currency"], "·", want["time_zone"])
        self.stage = "比對粉絲專頁"
        page = one((x for x in self.rows("me/accounts", fields="id,name")
                    if x["name"] == CFG["page_name"]), "粉絲專頁")
        print(CFG["page_name"])
        require(re.fullmatch(r"[0-9]+", page["id"]), "粉專欄位異常。")
        return page["id"]

    def names(self):
        page = self.find_account()
        self.stage = "檢查同名活動"
        require(not any(x["name"] == CFG["campaign_name"] for x in
                        self.rows(self.account + "/campaigns", fields="name")), "已存在同名活動。")
        print("廣告帳戶裡沒有同名活動。")
        return page

    def instagram(self, page):
        self.stage = "比對 Instagram"
        info = self._request(page, {"fields":"instagram_business_account{id,username}"})
        ig = info.get("instagram_business_account") or {}
        require(ig.get("username") == CFG["instagram_username"] and
                re.fullmatch(r"[0-9]+", ig.get("id", "")), "粉專連結的 IG 未能確認為指定名稱。")
        print("已核對粉專連結的 IG @" + CFG["instagram_username"] + "。")
        return ig["id"]

    def identify(self):
        page = self.names()
        return page, self.instagram(page)

    def geography(self):
        """排除地區的代碼要跟 Meta 現在查到的一樣，代碼變了就停，免得選錯地方。"""
        regions = CFG["adset"].get("exclude_regions", [])
        if not regions:
            return {}
        self.stage = "核對排除地區的代碼"
        found = list(self.rows("search", type="adgeolocation", location_types=["region"],
                               country_code=CFG["adset"]["country"], q="", locale="en_US"))
        for r in regions:
            row = one((x for x in found if x["country_code"] == CFG["adset"]["country"] and
                       x["type"] == "region" and x["name"] == r["name"]), r["label"])
            require(str(row["key"]) == str(r["key"]), r["label"] + "代碼已變動，停止以免選錯地區。")
        print("排除地區已核對：" + "、".join(r["label"] for r in regions), flush=True)
        return excluded_spec()

    def read_roles(self):
        if not taiwan():
            return
        self.stage = "唯讀核對台灣規範身分"
        self.roles = taiwan_roles(self.rows(self.account + "/adsets",
                                  fields="updated_time,regional_regulation_identities"))
        print("已沿用最近更新且有規範身分的組合內的受益人與出資者。", flush=True)

    def validate(self, edge, data, label):
        self.stage = label + "只驗證"
        started = time.monotonic()
        try:
            result = self._request(self.account + "/" + edge, {}, dict(data, execution_options=CHECK))
        finally:
            self.validate_seconds += time.monotonic() - started
        require(result.get("success") is True and "id" not in result,
                "回覆不是單純的驗證成功，已停止。")
        if self.create and edge in ("adcreatives", "ads"):
            require(self.journal is not None and len(self.passed) < len(REQUIRED) and
                    label == REQUIRED[len(self.passed)], "驗證次序不符。")
            self.mark("驗證通過", label)
            self.passed.append(label)
        print(label + "通過 Meta 只驗證，沒有建立。", flush=True)

    def mark(self, label, value):
        self.journal.write(json.dumps({label: value}, ensure_ascii=False) + "\n")
        self.journal.flush()
        os.fsync(self.journal.fileno())

    def add(self, edge, data, label):
        self.stage = label + "新建"
        require(self.create and self.journal is not None, "未進入建立流程。")
        if edge != "adimages":
            require(tuple(self.passed) == REQUIRED, "素材與廣告驗證尚未全部通過。")
        self.mark("送出前", label)
        started = time.monotonic()
        try:
            result = self._request(self.account + "/" + edge, {}, data)
        finally:
            self.create_seconds += time.monotonic() - started
        if edge == "adimages":
            value = one(result["images"].values(), "上傳結果")["hash"]
            require(re.fullmatch(r"[a-fA-F0-9]{32}", value), "圖片回覆異常。")
        else:
            value = str(result["id"])
            require(re.fullmatch(r"[0-9]+", value), "建立回覆異常。")
        self.mark(label, value)
        if edge in ("campaigns", "adsets", "ads"):
            # 每建一層就馬上讀回，確認在對的帳戶、名稱對、而且是暫停。
            self.stage = label + "回讀"
            started = time.monotonic()
            try:
                row = self._request(value, {"fields": "account_id,name,status"})
            finally:
                self.read_seconds += time.monotonic() - started
            require("act_" + str(row["account_id"]) == self.account and
                    row["name"] == data["name"] and row["status"] == "PAUSED",
                    "回讀的帳戶、名稱或暫停狀態不符。")
            print(label + "已建立並核對暫停，編號已存在本機紀錄。", flush=True)
        else:
            print(label + "已存進素材庫，識別碼已存在本機紀錄。", flush=True)
        return value


def guard(edge, data, writing):
    """送出前的最後一道檢查：只允許新建指定欄位，一律暫停，地區和申報不能被改掉。"""
    allowed = {
        "campaigns": set(campaign()),
        "adsets": set(adset({})) | {"campaign_id"},
        "adimages": {"bytes"},
        "adcreatives": {"name", "object_story_spec", "asset_feed_spec"},
        "ads": {"name", "adset_id", "adset_spec", "creative", "status"}
    }
    require(edge in allowed and set(data) <= allowed[edge] | {"execution_options"}, "非預期欄位。")
    if writing:
        require("execution_options" not in data and not ({"campaign_spec","adset_spec"} & data.keys()),
                "建立時禁止內嵌上層。")
    else:
        require(edge != "adimages" and data.get("execution_options") == ["validate_only"],
                "試跑禁止寫入或上傳。")
    if edge in ("campaigns", "adsets", "ads"):
        require(data.get("status") == "PAUSED", "只接受暫停。")
    for key in ("campaign_spec", "adset_spec"):
        if key in data:
            require(data[key].get("status") == "PAUSED", "上層也必須暫停。")
    if edge == "adsets" or "adset_spec" in data:
        group = data.get("adset_spec", data)
        if taiwan():
            roles = group.get("regional_regulation_identities") or {}
            require(group.get("regional_regulated_categories") == ["TAIWAN_UNIVERSAL"]
                    and set(roles) == set(TW_ROLES) and all(re.fullmatch(r"[1-9][0-9]*",v)
                    for v in roles.values()), "台灣申報欄位不完整。")
        target = group.get("targeting", {})
        require(target.get("geo_locations") == {"countries": [CFG["adset"]["country"]]} and
                target.get("excluded_geo_locations", {}) == excluded_spec(),
                "地區必須跟設定檔一樣。")
    if "adset_spec" in data:
        require(data["adset_spec"]["campaign_spec"] == campaign(), "活動設定不符。")
    if "campaign_spec" in data:
        require(data["campaign_spec"] == campaign(), "活動設定不符。")


def campaign():
    return dict(name=CFG["campaign_name"], objective="OUTCOME_TRAFFIC", buying_type="AUCTION",
                special_ad_categories=[], is_adset_budget_sharing_enabled=False, status="PAUSED")


def adset(excluded, parent=None, *, roles=None):
    a = CFG["adset"]
    targeting = dict(age_min=a["age_min"], geo_locations={"countries": [a["country"]]},
                     publisher_platforms=["facebook","instagram"],
                     facebook_positions=["feed","story"], instagram_positions=["stream","story"],
                     # 關掉自動擴大受眾，照設定檔的條件投。
                     targeting_automation={"advantage_audience": 0})
    if excluded:
        targeting["excluded_geo_locations"] = excluded
    spec = dict(name=a["name"], status="PAUSED",
                lifetime_budget=a["lifetime_budget"], start_time=a["start_time"],
                end_time=a["end_time"], destination_type="WEBSITE",
                optimization_goal="LINK_CLICKS", billing_event="IMPRESSIONS",
                bid_strategy="LOWEST_COST_WITHOUT_CAP", targeting=targeting,
                **({"campaign_id": parent} if parent else {"campaign_spec": campaign()}))
    if taiwan():
        spec.update(regional_regulated_categories=["TAIWAN_UNIVERSAL"],
                    regional_regulation_identities=roles)
    return spec


def pictures():
    result = {}
    for label, name in CFG["images"].items():
        data = (ROOT / name).read_bytes()
        require(data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff", name + " 不是 PNG 或 JPG。")
        result[label] = data
    return result


def creative(item, page, ig, hashes):
    """一則廣告兩張圖：限時動態用直式，其他版位用動態消息那張。"""
    feed_label, story_label = CFG["feed_image"], CFG["story_image"]
    feed = dict(ad_formats=["SINGLE_IMAGE"], optimization_type="PLACEMENT",
                images=[{"hash": hashes[r], "adlabels": [{"name": r}]} for r in (feed_label, story_label)],
                bodies=[{"text": item["body"]}],
                titles=[{"text": CFG["headline"]}],
                descriptions=[{"text": CFG["description"]}],
                call_to_action_types=[CFG["call_to_action"]], link_urls=[{"website_url": item["link_url"]}],
                asset_customization_rules=[
                    {"customization_spec": {"publisher_platforms": ["facebook","instagram"],
                     "facebook_positions": ["story"], "instagram_positions": ["story"]},
                     "image_label": {"name": story_label}},
                    {"customization_spec": {}, "image_label": {"name": feed_label}}])
    return dict(name=item["creative_name"], object_story_spec=dict(
        page_id=page, instagram_user_id=ig), asset_feed_spec=feed)


def ad(item, parent, content):
    return dict(name=item["ad_name"], status="PAUSED",
                creative=content, **({"adset_id": parent} if isinstance(parent, str)
                                     else {"adset_spec": parent}))


def preview():
    """不連線，只把會送出的設定列出來。編號類的值用文字代稱。"""
    roles = {k: "<沿用帳戶已申報的身分>" for k in TW_ROLES} if taiwan() else None
    hashes = {label: "<上傳後取得>" for label in CFG["images"]}
    plan = dict(campaign=campaign(), adset=adset(excluded_spec(), "<本次新活動>", roles=roles),
                creatives=[creative(i, "<粉專>", "<IG>", hashes) for i in CFG["ads"]],
                ads=[ad(i, "<本次新廣告組合>", {"creative_id": "<" + i["creative_name"] + ">"}) for i in CFG["ads"]])
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    for label, name in CFG["images"].items():
        if not (ROOT / name).is_file():
            print("提醒：還沒放圖片", name)
    print("以上只在本機列出，沒有連線。活動、廣告組合、廣告都是 PAUSED。")


def run(g):
    require(not LEDGER.exists(), "已有送出紀錄，請先人工核對，禁止重跑。")
    if not g.create:
        g.names()
        g.read_roles()
        g.validate("adsets", adset(g.geography(), roles=g.roles), "廣告組合")
        return

    g.stage = "讀取圖片"
    images = pictures()
    page, ig = g.identify()
    excluded = g.geography()
    g.read_roles()
    # 獨佔建立紀錄檔。即使送出後斷線，也會留下最後嘗試的位置。
    g.stage = "建立本次專用紀錄"
    with os.fdopen(os.open(LEDGER, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                   "w", encoding="utf8") as log:
        g.journal = log
        # 圖片沒有「只驗證」模式，所以先傳圖，再驗證素材和廣告，全部通過才建活動。
        hashes = {r: g.add("adimages", {"bytes": base64.b64encode(b).decode("ascii")},
                           "圖片 " + r) for r, b in images.items()}
        require(len(set(hashes.values())) == len(images), "不同圖片取得重複識別碼，停止。")
        finish(g, page, ig, excluded, hashes)


def resume(g):
    """圖片傳完、但素材或廣告驗證沒過時用。只接受「還沒開始建活動」的紀錄。"""
    require(g.create and not g.passed and g.journal is None, "不能重複接續。")
    g.resuming = True
    g.stage = "檢查既有紀錄"
    # 不建立檔案、不截斷，僅能在原檔尾端寫入，並排除並行執行。
    with os.fdopen(os.open(LEDGER, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW),
                   "a+", encoding="utf8") as log:
        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        log.seek(0)
        raw = log.read()
        rows = [json.loads(line) for line in raw.splitlines()]
        labels = ["圖片 " + r for r in CFG["images"]]
        require(raw.endswith("\n") and len(rows) >= 2 * len(labels), "紀錄不完整，禁止重跑。")
        hashes = {}
        for i, label in enumerate(labels):
            row = rows[i*2+1]
            require(rows[i*2] == {"送出前": label} and list(row) == [label] and
                    re.fullmatch(r"[0-9a-fA-F]{32}", row[label]), "圖片紀錄不完整。")
            hashes[label[3:]] = row[label]
        require(len(set(hashes.values())) == len(labels), "圖片識別碼重複。")
        rest = rows[2 * len(labels):]
        require(all(list(r)[0] in ("接續", "驗證通過") for r in rest),
                "紀錄顯示已經開始建立活動，不能接續。請到廣告管理員核對後人工處理。")
        passed = [r["驗證通過"] for r in rest if "驗證通過" in r]
        require(tuple(passed) == REQUIRED[:len(passed)] and len(passed) < len(REQUIRED), "驗證紀錄與設定檔不符。")
        print("沿用已上傳的圖片，已通過驗證", len(passed), "項，從下一項接著做。", flush=True)
        page, ig = g.identify()
        excluded = g.geography()
        g.read_roles()
        g.journal = log
        g.passed.extend(passed)
        g.mark("接續", REQUIRED[len(passed)] + " 只驗證")
        finish(g, page, ig, excluded, hashes)


def finish(g, page, ig, excluded, hashes):
    items = {i["id"]: i for i in CFG["ads"]}
    specs = {v: creative(i, page, ig, hashes) for v, i in items.items()}
    for label in REQUIRED[len(g.passed):]:
        v = label[3:]
        if label.startswith("素材 "):
            g.validate("adcreatives", specs[v], label)
        else:
            # 這時還沒有新活動、組合或素材的編號，所以把要建立的設定內嵌進只驗證的請求。
            g.validate("ads", ad(items[v], adset(excluded, roles=g.roles), specs[v]), label)
    require(tuple(g.passed) == REQUIRED, "尚未通過全部驗證。")
    cid = g.add("campaigns", campaign(), "活動")
    group = g.add("adsets", adset(excluded, cid, roles=g.roles), "廣告組合")
    ids = {v: g.add("adcreatives", specs[v], "素材 " + v) for v in items}
    for v in items:
        g.add("ads", ad(items[v], group, {"creative_id": ids[v]}), "廣告 " + v)
    g.mark("完成", True)


# ---------- 建完讀回核對（唯讀） ----------

def records():
    rows = [json.loads(line) for line in LEDGER.read_text(encoding="utf8").splitlines()]
    require(rows and rows[-1] == {"完成":True}, "建立紀錄未完成。")
    result = {}
    for key in ["活動","廣告組合"] + list(REQUIRED) + ["圖片 " + r for r in CFG["images"]]:
        values = [row[key] for row in rows if key in row]
        pattern = r"[a-fA-F0-9]{32}" if key.startswith("圖片") else r"[0-9]+"
        require(len(values)==1 and re.fullmatch(pattern,values[0]),"本次紀錄不完整。")
        result[key]=values[0]
    return result


def verify(g):
    ids = records()
    # 唯讀核對帳戶與身分。已經建好了，所以不再做同名檢查。
    page = g.find_account()
    ig = g.instagram(page)
    def get(label, fields, paused=True):
        g.stage = label
        data = g._request(ids[label],{"fields":"account_id,name,"+("status,effective_status," if paused else "")+fields})
        require("act_"+str(data["account_id"])==g.account,"帳戶不符。")
        if paused:
            require(data["status"]=="PAUSED","未核對到暫停狀態。")
            print(label,"PAUSED", "實際狀態亦暫停" if data["effective_status"]=="PAUSED" else "實際狀態 "+str(data["effective_status"])+"，需另核對")
        return data
    missing, diff = [], []
    def check(field, actual, expected):
        if actual is None:
            missing.append(g.stage+" "+field)
        elif actual!=expected:
            diff.append(g.stage+" "+field)
    c = get("活動","objective,buying_type,special_ad_categories,is_adset_budget_sharing_enabled")
    for k,v in campaign().items():
        check(k,c.get(k), v if k!="special_ad_categories" or c.get(k)!=["NONE"] else ["NONE"])
    s = get("廣告組合","campaign_id,lifetime_budget,start_time,end_time,optimization_goal,billing_event,bid_strategy,targeting,regional_regulated_categories,regional_regulation_identities,destination_type")
    spec = adset(excluded_spec(),ids["活動"])
    for k,v in spec.items():
        if k in ("targeting","regional_regulation_identities"):continue
        if k in ("start_time","end_time"):
            check(k,datetime.fromisoformat(s[k]),datetime.fromisoformat(v))
        elif k=="lifetime_budget":check(k,int(s[k]),v)
        else: check(k,s.get(k),v)
    t = s["targeting"]
    for k in ("publisher_platforms","facebook_positions","instagram_positions"):
        check(k,sorted(t.get(k,[])),sorted(spec["targeting"][k]))
    check("年齡下限",t.get("age_min"),CFG["adset"]["age_min"])
    check("年齡上限",t.get("age_max",65),65)
    check("性別",t.get("genders") or [1,2],[1,2])
    check("興趣",bool(t.get("interests") or t.get("flexible_spec")),False)
    check("自動受眾",t.get("targeting_automation",{}).get("advantage_audience"),0)
    check("國家",t["geo_locations"].get("countries"),[CFG["adset"]["country"]])
    check("排除地區",sorted(str(r["key"]) for r in t.get("excluded_geo_locations",{}).get("regions",[])),
          sorted(str(r["key"]) for r in CFG["adset"].get("exclude_regions", [])))
    if taiwan():
        check("受益人及出資者",all(s.get("regional_regulation_identities",{}).get(k) for k in TW_ROLES),True)
    hashes = {r:ids["圖片 "+r] for r in CFG["images"]}
    for item in CFG["ads"]:
        v = item["id"]
        data = get("素材 "+v,"object_story_spec,asset_feed_spec,instagram_user_id,actor_id",False)
        expected = creative(item,page,ig,hashes)
        # Meta 有時會在素材名稱後面加日期和字碼，前面相同就算對。
        check("名稱",str(data.get("name","")).startswith(expected["name"]),True)
        story = data.get("object_story_spec",{})
        check("粉專",story.get("page_id",data.get("actor_id")),page)
        check("IG",story.get("instagram_user_id",data.get("instagram_user_id")),ig)
        feed = data.get("asset_feed_spec",{})
        ref = expected["asset_feed_spec"]
        for key in ["bodies","titles","descriptions","link_urls"]:
            prop = "website_url" if key=="link_urls" else "text"
            check(key,[d.get(prop) for d in feed.get(key,[])],[ref[key][0][prop]])
        for key in ["call_to_action_types","ad_formats","optimization_type"]:
            check(key,feed.get(key),ref[key])
        check("圖片",sorted(x.get("hash","") for x in feed.get("images",[])),sorted(x["hash"] for x in ref["images"]))
        def by_position(f):
            mapping = {lab["name"]:im["hash"] for im in f.get("images",[]) for lab in im.get("adlabels",[])}
            rules = f.get("asset_customization_rules",[])
            return sorted((tuple(sorted(r.get("customization_spec",{}).get("facebook_positions",[]))),
                           tuple(sorted(r.get("customization_spec",{}).get("instagram_positions",[]))),
                           mapping.get(r.get("image_label",{}).get("name"))) for r in rules)
        check("版位配圖",by_position(feed),by_position(ref))
        a = get("廣告 "+v,"adset_id,campaign_id,creative{id}")
        check("名稱",a["name"],item["ad_name"])
        check("活動",a["campaign_id"],ids["活動"])
        check("廣告組合",a["adset_id"],ids["廣告組合"])
        check("素材",a["creative"]["id"],ids["素材 "+v])
    print("未回傳欄位",missing,"差異",diff)
    g.stage = "花費"
    metrics = list(g.rows(ids["活動"]+"/insights",fields="spend,impressions",date_preset="maximum",level="ad"))
    spent = sum(Decimal(r["spend"]) for r in metrics)
    print("本活動累計花費", CFG["account"]["currency"], spent, "曝光", sum(int(r["impressions"]) for r in metrics),
          "沒有投放報表列" if not metrics else "已取得投放報表")
    require(not diff and not spent,"有差異或非零花費，停止。")
    print("讀回核對完成：設定相符、全部暫停、花費為 0。")


def main():
    started = time.monotonic()
    g = None
    try:
        args = sys.argv[1:]
        require(args in ([], ["--preview"], ["--validate"], ["--create"], ["--resume"], ["--verify"]), "指令不符。")
        setup()
        if args == ["--preview"]:
            preview()
            return 0
        create = args in (["--create"], ["--resume"])
        if create:
            # 建立一定要有人在終端機親手輸入，程式不接受用參數或管線帶入。
            require(sys.stdin.isatty() and input("正式新建前請輸入確認語：") == "可以建",
                    "未收到確認。")
        started = time.monotonic()
        g = Graph(create)
        if args == ["--verify"]:
            g.stage = "身分"
            verify(g)
        elif args == ["--resume"]:
            resume(g)
        else:
            run(g)
        return 0
    except Stop as e:
        print("停止於", g.stage if g else "開始前", "·", e)
    except (Exception, KeyboardInterrupt) as exc:
        print("停止於", g.stage if g else "開始前", "·", type(exc).__name__, "· 不自動重試。")
    finally:
        print(f"本次耗時 {time.monotonic() - started:.2f} 秒")
    return 1


if __name__ == "__main__":
    sys.exit(main())
