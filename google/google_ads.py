"""用 Google Ads API 建一檔搜尋廣告：先只驗證，說「可以建」才建，全部暫停。

所有設定都讀同資料夾的 campaign.json，程式裡沒有帳戶編號、文案或預算。
只用 Python 內建模組（3.11 以上），不印出密鑰，請求失敗不自動重送。

用法：
  python3 google_ads.py preview            只在本機列出會送出的設定，不連線
  python3 google_ads.py inspect [地名]     唯讀：核對帳戶、列出可用的地區代碼
  python3 google_ads.py validate           送到 Google 只驗證，不建立
  python3 google_ads.py create 可以建      建立（必須先 validate 過同一份設定）
  python3 google_ads.py verify             唯讀：讀回剛建的活動，跟設定逐項比對
"""
import json, hashlib, os, re, sys, unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import urlencode
from http.client import HTTPSConnection

ROOT = Path(__file__).resolve().parent
API = 'v26'
CONFIG = ROOT/'campaign.json'
VALIDATED = ROOT/'.validated.sha256'   # 通過只驗證的那份設定的指紋
SENT = ROOT/'.create-once'             # 送出建立請求前先寫下，確保只建一次
REPORT = ROOT/'建立核對表.md'
PLACEHOLDER = '0000000000'

def check(condition, msg):
    if not condition:
        raise SystemExit(msg)

def load():
    """讀設定檔並檢查格式。回傳 (設定, 'customers/帳戶編號')。"""
    check(CONFIG.is_file(), '找不到 campaign.json，請先複製 campaign.example.json 再填入自己的內容。')
    cfg = json.loads(CONFIG.read_text(encoding='utf8'))
    cid = str(cfg['account']['customer_id']).replace('-', '')
    check(re.fullmatch(r'[0-9]{10}', cid) and cid != PLACEHOLDER, '請在 campaign.json 填入自己的 Google Ads 帳戶編號（10 碼）。')
    c = cfg['campaign']
    for key in ('start_date', 'end_date'):
        check(re.fullmatch(r'\d{4}-\d{2}-\d{2}', c[key]), key + ' 請寫成 2027-01-31 這種格式。')
    check(c['start_date'] <= c['end_date'], '結束日不能早於開始日。')
    check(isinstance(c['total_budget'], int) and c['total_budget'] > 0, '總預算請填正整數。')
    check(c['final_url'].startswith('https://'), '到達網址請用 https:// 開頭。')
    check(c['include_locations'] and all(re.fullmatch(r'[0-9]+', str(x)) for x in c['include_locations'] + c.get('exclude_locations', [])),
          '地區請填地區代碼（用 inspect 查）。')
    check(cfg['ad_groups'] and len({g['name'] for g in cfg['ad_groups']}) == len(cfg['ad_groups']), '廣告群組名稱不能重複。')
    return cfg, 'customers/' + cid

def request(host, path, data, token=None):
    conn = HTTPSConnection(host, timeout=45)
    try:
        if token is None:
            headers = {'Content-Type':'application/x-www-form-urlencoded'}
            payload = urlencode(data).encode()
        else:
            headers = {'Content-Type':'application/json', 'Authorization':'Bearer '+token}
            payload = json.dumps(data, ensure_ascii=False).encode()
        conn.request('POST', path, payload, headers)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            result = json.loads(raw or b'{}')
        except ValueError:
            raise SystemExit(f'HTTP {resp.status} 回應並非 JSON，已停止。')
        if resp.status != 200 or 'error' in result:
            # 只印錯誤代碼和欄位位置，不印原始回應，避免把帳戶資料帶出來。
            err = result.get('error',{})
            codes = []
            if token and isinstance(err,dict):
                for d in err.get('details',[]):
                    for e in d.get('errors',[]):
                        code = next(iter(e.get('errorCode',{}).values()),'UNKNOWN')
                        loc = '.'.join(f.get('fieldName','')+('['+str(f['index'])+']' if 'index' in f else '') for f in e.get('location',{}).get('fieldPathElements',[]))
                        if re.fullmatch(r'[A-Z0-9_]+',code) and re.fullmatch(r'[A-Za-z0-9_.\[\]]*',loc):
                            codes.append(code+' '+loc)
            elif err in ('invalid_grant','invalid_client','invalid_scope','unauthorized_client'):
                codes.append(err)
            raise SystemExit(f'HTTP {resp.status} 已停止。'+' '.join(codes))
        return result
    finally:
        conn.close()

def connect(cfg, C):
    """用本機的授權檔換一張短期通行證。只允許 search 和 mutate 兩種請求。"""
    adc = Path(cfg['credentials_file']).expanduser()
    check(adc.is_file(), '找不到授權檔，請確認 credentials_file 的路徑。')
    creds = json.loads(adc.read_text())
    check(creds.get('type')=='authorized_user', '授權檔格式不符。')
    params = {k:creds[k] for k in ('refresh_token','client_id','client_secret')}
    auth = request('oauth2.googleapis.com','/token',dict(params,grant_type='refresh_token'))
    token = auth['access_token']
    def api(method, data):
        check(method in ('search','mutate'), '不允許的請求')
        return request('googleads.googleapis.com','/'+API+'/'+C+'/googleAds:'+method,data,token)
    return api

def search(api, query):
    rows = []
    body = {'query':query}
    while True:
        page = api('search',body)
        rows.extend(page.get('results',[]))
        if not page.get('nextPageToken'):
            return rows
        body['pageToken'] = page['nextPageToken']

def quoted(text):
    check("'" not in text and '\\' not in text, '名稱裡不能有單引號或反斜線。')
    return "'" + text + "'"

def preflight(api, cfg, C):
    """確認連到的就是設定檔寫的那個帳戶，而且沒有同名活動。"""
    acct = cfg['account']
    rows = search(api,'SELECT customer.id, customer.descriptive_name, customer.currency_code, customer.time_zone, customer.manager FROM customer')
    check(len(rows)==1, '無法確認唯一帳戶')
    a = rows[0]['customer']
    check('customers/'+str(a['id'])==C and a['descriptiveName']==acct['name'] and a['currencyCode']==acct['currency']
          and a['timeZone']==acct['time_zone'] and not a.get('manager'), '帳戶核對失敗：名稱、幣別或時區跟設定檔不同。')
    print('已核對', acct['name'], acct['currency'], acct['time_zone'])
    name = cfg['campaign']['name']
    existing = search(api,"SELECT campaign.id, campaign.name, campaign.status FROM campaign WHERE campaign.name = "+quoted(name)+" AND campaign.status IN ('ENABLED','PAUSED','REMOVED')")
    check(not existing, '發現同名活動，禁止重建。')
    print('帳戶裡沒有同名活動。')

def constants(api, cfg):
    c = cfg['campaign']
    check(re.fullmatch(r'[A-Za-z_]{2,6}', c['language']['code']) and re.fullmatch(r'[A-Z]{2}', c['country_code']), '語言或國家代碼格式不符。')
    lang = search(api,"SELECT language_constant.id, language_constant.code, language_constant.name FROM language_constant WHERE language_constant.code = '"+c['language']['code']+"'")
    geo = search(api,"SELECT geo_target_constant.id, geo_target_constant.name, geo_target_constant.target_type, geo_target_constant.canonical_name FROM geo_target_constant WHERE geo_target_constant.country_code = '"+c['country_code']+"' AND geo_target_constant.status = 'ENABLED'")
    return [x['languageConstant'] for x in lang],[x['geoTargetConstant'] for x in geo]

def inspect(api, cfg, C, word=None):
    preflight(api, cfg, C)
    languages, geo = constants(api, cfg)
    print('語言', [(x['code'],x['id']) for x in languages])
    print('地區代碼總數', len(geo), dict(Counter(x['targetType'] for x in geo)))
    if word:
        shown = [x for x in geo if word.lower() in (x['name']+' '+x.get('canonicalName','')).lower()]
    else:
        shown = [x for x in geo if x['targetType'] in ('Country','Region','County','Province')]
        print('（只列國家和縣市層級。要找更小的地區，在 inspect 後面加地名，例如 inspect Penghu）')
    for x in shown:
        print(' ', x['id'], x['name'], x['targetType'])
    actions = search(api,"SELECT conversion_action.name, conversion_action.category, conversion_action.primary_for_goal FROM conversion_action WHERE conversion_action.status = 'ENABLED' AND conversion_action.primary_for_goal = TRUE")
    print('主要轉換動作的類別', sorted({x['conversionAction']['category'] for x in actions}) or '沒有（開投前要先設定，不然後台不會記錄成效）')

def width(s):
    """Google 的字數算法：全形字算 2，半形算 1。"""
    return sum(2 if unicodedata.east_asian_width(ch) in 'WF' else 1 for ch in s)

def build(cfg, C):
    """把設定檔變成一項一項的新增操作。活動、群組、廣告一律暫停。"""
    c = cfg['campaign']
    banned = [w for w in c.get('banned_words', []) if w]
    ops = []
    def add(kind,**obj):
        if kind in ('campaign','adGroup','adGroupAd'):
            obj['status'] = 'PAUSED'
        ops.append({kind+'Operation':{'create':obj}})
    budget = C+'/campaignBudgets/-1'
    campaign = C+'/campaigns/-2'
    add('campaignBudget',resourceName=budget, name=c.get('budget_name') or c['name']+' 總預算',
        period='CUSTOM_PERIOD', totalAmountMicros=str(c['total_budget']*1000000), explicitlyShared=False,
        deliveryMethod='STANDARD')
    add('campaign',resourceName=campaign,name=c['name'],campaignBudget=budget,
        advertisingChannelType='SEARCH',maximizeConversions={},
        containsEuPoliticalAdvertising='DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING',
        startDateTime=c['start_date']+' 00:00:00',endDateTime=c['end_date']+' 23:59:59',
        networkSettings=dict(targetGoogleSearch=True,targetSearchNetwork=bool(c.get('search_partners', False)),
                             targetContentNetwork=False,targetPartnerSearchNetwork=False),
        aiMaxSetting=dict(enableAiMax=False),
        geoTargetTypeSetting=dict(positiveGeoTargetType='PRESENCE',negativeGeoTargetType='PRESENCE'))
    exclude = [str(x) for x in c.get('exclude_locations', [])]
    for gid in [str(x) for x in c['include_locations']]+exclude:
        add('campaignCriterion',campaign=campaign,negative=gid in exclude,
            location={'geoTargetConstant':'geoTargetConstants/'+gid})
    add('campaignCriterion',campaign=campaign,language={'languageConstant':'languageConstants/'+str(c['language']['id'])})
    for term in c.get('negative_keywords', []):
        add('campaignCriterion',campaign=campaign,negative=True,keyword=dict(text=term,matchType='PHRASE'))
    groups = {g['name']:C+'/adGroups/-'+str(i) for i,g in enumerate(cfg['ad_groups'],3)}
    for name,ref in groups.items():
        add('adGroup',resourceName=ref,campaign=campaign,name=name,type='SEARCH_STANDARD')
    for g in cfg['ad_groups']:
        ref = groups[g['name']]
        check(g['keywords'], g['name']+' 沒有關鍵字')
        for term in g['keywords']:
            # [完全比對] 或 "詞組比對"，其他寫法不收，免得誤開廣泛比對。
            check(len(term)>2 and (term[0]+term[-1]) in ('[]','""'), '關鍵字格式錯誤：'+term)
            add('adGroupCriterion',adGroup=ref,keyword=dict(text=term[1:-1],
                matchType='EXACT' if term.startswith('[') else 'PHRASE'))
        for term in g.get('negative_keywords', []):
            add('adGroupCriterion',adGroup=ref,negative=True,keyword=dict(text=term,matchType='PHRASE'))
    for g in cfg['ad_groups']:
        rsa = {}
        for field,limit,low,high in [('headlines',30,3,15),('descriptions',90,2,4)]:
            strings = cfg.get('shared_'+field, [])+g.get(field, [])
            check(len(set(strings))==len(strings) and low<=len(strings)<=high, f"{g['name']} 的 {field} 要 {low} 到 {high} 則，而且不能重複。")
            for s in strings:
                check(width(s)<=limit, f'超過 {limit} 個半形字：'+s)
                check(not any(w in s for w in banned) and not re.search(r'[{}]',s), '文案含有不能寫的說法：'+s)
            rsa[field] = [{'text':s} for s in strings]
        add('adGroupAd',adGroup=groups[g['name']],ad=dict(finalUrls=[c['final_url']],responsiveSearchAd=rsa))
    check(all(list(next(iter(op.values())))==['create'] for op in ops), '操作清單只能有新增。')
    return ops

def digest(ops):
    return hashlib.sha256(json.dumps(ops,sort_keys=True).encode()).hexdigest()

# ---------- 建完讀回核對（唯讀） ----------

def read_back(api, C, ref):
    campaign_id = ref.split('/')[-1]
    def query(resource,fields,where='campaign.id = '+campaign_id):
        return search(api,'SELECT '+fields+' FROM '+resource+' WHERE '+where)
    campaigns = query('campaign','campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, campaign.campaign_budget, campaign.start_date_time, campaign.end_date_time, campaign.bidding_strategy_type, campaign.maximize_conversions.target_cpa_micros, campaign.network_settings.target_google_search, campaign.network_settings.target_search_network, campaign.network_settings.target_content_network, campaign.network_settings.target_partner_search_network, campaign.ai_max_setting.enable_ai_max, campaign.geo_target_type_setting.positive_geo_target_type, campaign.geo_target_type_setting.negative_geo_target_type, campaign.contains_eu_political_advertising, campaign.asset_automation_settings')
    check(len(campaigns)==1 and campaigns[0]['campaign']['resourceName']==ref, '活動識別不符。')
    c = campaigns[0]['campaign']
    bref = c['campaignBudget']
    check(re.fullmatch(C+'/campaignBudgets/[0-9]+',bref), '預算識別不符。')
    budgets = query('campaign_budget','campaign_budget.id, campaign_budget.name, campaign_budget.period, campaign_budget.total_amount_micros, campaign_budget.explicitly_shared, campaign_budget.delivery_method',"campaign_budget.resource_name = '"+bref+"'")
    check(len(budgets)==1, '預算數量不符。')
    groups = query('ad_group','ad_group.id, ad_group.name, ad_group.status, ad_group.type, ad_group.campaign')
    ads = query('ad_group_ad','ad_group_ad.ad_group, ad_group_ad.status, ad_group_ad.ad.id, ad_group_ad.ad.type, ad_group_ad.ad.final_urls, ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions')
    crit = query('campaign_criterion','campaign_criterion.type, campaign_criterion.negative, campaign_criterion.status, campaign_criterion.location.geo_target_constant, campaign_criterion.language.language_constant, campaign_criterion.keyword.text, campaign_criterion.keyword.match_type')
    keys = query('ad_group_criterion','ad_group_criterion.ad_group, ad_group_criterion.status, ad_group_criterion.negative, ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type')
    goals = query('campaign_conversion_goal','campaign_conversion_goal.category, campaign_conversion_goal.origin, campaign_conversion_goal.biddable')
    return dict(campaign=c,campaignBudget=budgets[0]['campaignBudget'],adGroup=[x['adGroup'] for x in groups],adGroupAd=[x['adGroupAd'] for x in ads],campaignCriterion=[x['campaignCriterion'] for x in crit],adGroupCriterion=[x['adGroupCriterion'] for x in keys],goals=[x['campaignConversionGoal'] for x in goals if x['campaignConversionGoal'].get('biddable')])

def compare(cfg, ops, data):
    def expected(k):
        return [o[k+'Operation']['create'] for o in ops if k+'Operation' in o]
    c,b = data['campaign'],data['campaignBudget']
    report = ['# '+cfg['campaign']['name']+'｜建立後核對表','',
        f"帳戶：{cfg['account']['name']}。左欄是通過只驗證的設定，右欄是 Google Ads API {API} 讀回的資料。這支核對程式只讀取，不修改。",'',
        '| 核對項目 | 設定 | 實際讀回 | 判定 |','| --- | --- | --- | --- |']
    def fmt(x):
        if isinstance(x,bool): return '開啟' if x else '關閉'
        if isinstance(x,list): return '、'.join(map(str,x)) or '無'
        return str(x).replace('|','／')
    def row(label,want,got,note=None):
        report.append('| '+' | '.join([label,fmt(want),fmt(got),note or ('符合' if want==got else '**差異**')])+' |')
    campaign = expected('campaign')[0]
    budget = expected('campaignBudget')[0]
    for k,l in [('name','活動名稱'),('status','活動狀態'),('advertisingChannelType','類型'),('startDateTime','開始'),('endDateTime','結束')]:
        row(l,campaign[k],c.get(k))
    # 不共用的預算，Google 會直接用活動名稱當預算名稱，所以兩種都算對。
    row('預算名稱',budget['name'],b['name'],'符合（Google 改用活動名稱）' if b['name']==campaign['name']!=budget['name'] else None)
    row('預算週期',budget['period'],b['period'])
    row('總預算',cfg['campaign']['total_budget'],int(b.get('totalAmountMicros',0))/1000000)
    row('跨活動共用',False,b.get('explicitlyShared'))
    row('出價策略','MAXIMIZE_CONVERSIONS',c.get('biddingStrategyType'))
    row('不設目標 CPA','未設定',c.get('maximizeConversions',{}).get('targetCpaMicros') or '未設定')
    goals = sorted(x['category'] for x in data['goals'])
    row('出價會算進去的轉換類別','請自己確認',goals,'**要人看**：這些是不是你要的成交動作')
    for k,l in [('targetGoogleSearch','Google 搜尋'),('targetSearchNetwork','搜尋夥伴'),('targetPartnerSearchNetwork','其他夥伴搜尋'),('targetContentNetwork','多媒體聯播網')]:
        row(l,campaign['networkSettings'][k],c['networkSettings'].get(k))
    row('AI Max',False,c['aiMaxSetting'].get('enableAiMax'))
    auto = {x['assetAutomationType']:x['assetAutomationStatus'] for x in c.get('assetAutomationSettings',[])}
    row('自動產生文字素材','OPTED_OUT',auto.get('TEXT_ASSET_AUTOMATION'))
    for k,l in [('positiveGeoTargetType','投放地區判定'),('negativeGeoTargetType','排除地區判定')]:
        row(l,'PRESENCE',c['geoTargetTypeSetting'].get(k))
    criteria = data['campaignCriterion']
    def locations(items,negative):
        return sorted(i['location']['geoTargetConstant'].split('/')[-1] for i in items if 'location' in i and i.get('negative',False)==negative)
    for negative,label in [(False,'投放地區'),(True,'排除地區')]:
        row(label+'（地區代碼）',locations(expected('campaignCriterion'),negative),locations(criteria,negative))
    row('語言',[x['language']['languageConstant'] for x in expected('campaignCriterion') if 'language' in x],
        [x['language']['languageConstant'] for x in criteria if 'language' in x and not x.get('negative')])
    row('活動及群組條件狀態',['ENABLED'],sorted(set(x['status'] for x in criteria+data['adGroupCriterion'])))
    def keywords(items,ref=None,neg=True):
        return sorted(i['keyword']['text']+' '+i['keyword']['matchType'] for i in items if 'keyword' in i and i.get('negative',False)==neg and i.get('adGroup')==ref)
    row('活動排除字',keywords(expected('campaignCriterion')),keywords(criteria))
    row('群組總數',len(expected('adGroup')),len(data['adGroup']))
    row('廣告總數',len(expected('adGroupAd')),len(data['adGroupAd']))
    for group in expected('adGroup'):
        name = group['name']
        matches = [x for x in data['adGroup'] if x['name']==name]
        row(name+' 數量',1,len(matches))
        if len(matches)!=1: continue
        actual = matches[0]
        a,z = group['resourceName'],actual['resourceName']
        row(name+' 狀態',group['status'],actual['status'])
        row(name+' 類型',group['type'],actual['type'])
        for neg,label in [(False,'關鍵字'),(True,'排除字')]:
            row(name+' '+label,keywords(expected('adGroupCriterion'),a,neg),keywords(data['adGroupCriterion'],z,neg))
        ads = [x for x in data['adGroupAd'] if x['adGroup']==z]
        row(name+' 廣告數量',1,len(ads))
        if len(ads)!=1: continue
        ad = ads[0]
        wanted = next(x for x in expected('adGroupAd') if x['adGroup']==a)
        row(name+' 廣告狀態',wanted['status'],ad['status'])
        row(name+' 廣告類型','RESPONSIVE_SEARCH_AD',ad['ad']['type'])
        row(name+' 到達網址',wanted['ad']['finalUrls'],ad['ad']['finalUrls'])
        for k,label in [('headlines','標題'),('descriptions','說明')]:
            exp = [x['text'] for x in wanted['ad']['responsiveSearchAd'][k]]
            got = [x['text'] for x in ad['ad']['responsiveSearchAd'][k]]
            row(name+' '+label+'數量',len(exp),len(got))
            for n,line in enumerate(exp,1):
                row(name+' '+label+str(n),line,got[n-1] if len(got)>=n else '缺少')
    report.extend(['','## 打開之前，自己再看這幾件事','',
        '- 廣告審核過了沒。這張表只比對設定，審核結果要到後台看。',
        '- 關鍵字會不會太少人搜尋。',
        '- 結束日期設了沒、總預算對不對。',
        '- 帳戶把哪些動作算成轉換。上面「出價會算進去的轉換類別」如果不是你要的成交動作，開投後成效數字會不準。'])
    return report

def verify(cfg, C, ops):
    receipt = SENT.read_text().splitlines() if SENT.is_file() else []
    check(len(receipt)==2 and re.fullmatch(C+'/campaigns/[0-9]+',receipt[1]), '找不到完整的建立紀錄。')
    check(receipt[0]==digest(ops) and VALIDATED.is_file() and receipt[0]==VALIDATED.read_text().strip(), '設定檔在建立之後改過，無法比對。')
    report = compare(cfg, ops, read_back(connect(cfg, C), C, receipt[1]))
    REPORT.write_text('\n'.join(report)+'\n', encoding='utf8')
    verdicts = Counter(x.split('|')[-2].strip() for x in report if x.startswith('| ') and not x.startswith(('| 核對項目','| ---')))
    print('核對表已寫到', REPORT.name, dict(verdicts))
    for line in report:
        if '**差異**' in line or '**要人看**' in line or 'PAUSED' in line:
            print(line)

def main():
    args = sys.argv[1:]
    check(args[:1]==['inspect'] and len(args)<=2 or args in (['preview'],['validate'],['create','可以建'],['verify']),
          '請指定 preview、inspect、validate 或 verify。建立要寫成：create 可以建')
    cfg, C = load()
    ops = build(cfg, C)
    if args==['preview']:
        text = json.dumps(ops,ensure_ascii=False,indent=2).replace(C, 'customers/<帳戶>')
        print(text)
        print('共', len(ops), '項新增操作，全部只在本機列出，沒有連線。')
        return
    if args[0]=='inspect':
        inspect(connect(cfg, C), cfg, C, args[1] if len(args)==2 else None)
        return
    if args==['verify']:
        verify(cfg, C, ops)
        return
    validate = args==['validate']
    check(not SENT.exists(), '已送出或結果未確定，禁止重送。請先到後台確認有沒有建成。')
    fingerprint = digest(ops)
    if not validate:
        check(VALIDATED.is_file() and VALIDATED.read_text().strip()==fingerprint, '這份設定還沒通過只驗證（或驗證後改過），請先跑 validate。')
    api = connect(cfg, C)
    preflight(api, cfg, C)
    languages, geo = constants(api, cfg)
    lang = cfg['campaign']['language']
    check(any(str(x['id'])==str(lang['id']) and x['code']==lang['code'] for x in languages), '語言代碼不可用')
    wanted = {str(x) for x in cfg['campaign']['include_locations']+cfg['campaign'].get('exclude_locations', [])}
    check(wanted<={str(x['id']) for x in geo}, '有地區代碼不在這個國家的可用清單裡')
    body = {'mutateOperations':ops,'partialFailure':False,'validateOnly':validate}
    if not validate:
        # 連線前先佔住「只能建一次」的名額。就算送出後斷線，也不會重送出第二檔。
        with SENT.open('x') as f:
            f.write(fingerprint+'\n')
            f.flush()
            os.fsync(f.fileno())
    result = api('mutate',body)
    check(not result.get('partialFailureError'), '部分操作驗證失敗，已停止。')
    if validate:
        check(not result.get('mutateOperationResponses'), '收到非預期的寫入回應，已停止。')
        VALIDATED.write_text(fingerprint)
        print('Google Ads API 只驗證通過，沒有建立任何東西。共', len(ops), '項。')
    else:
        responses = result.get('mutateOperationResponses',[])
        check(len(responses)==len(ops), '回傳筆數不符，禁止重送。')
        name = responses[1]['campaignResult']['resourceName']
        check(re.fullmatch(C+'/campaigns/[0-9]+',name), '活動識別不符。')
        with SENT.open('a') as f:
            f.write(name+'\n')
        print('已建立，全部暫停。請接著跑 verify 讀回核對。')

if __name__=='__main__':
    try:
        main()
    except Exception as e:
        # 只印錯誤類別，不印內容，避免把授權資料帶進畫面。
        sys.exit('已停止，錯誤類別 '+type(e).__name__)
