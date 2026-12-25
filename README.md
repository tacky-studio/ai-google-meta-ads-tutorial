# 用 AI 建 Google 和 Meta 廣告｜程式通用版

這是我在影片「不會寫程式，也能用 AI 建 Google 和 Meta 廣告」裡，請 AI（OpenAI 的 Codex）幫我寫的兩支程式。原本的程式寫死了我的廣告帳戶和那一次的企劃，這裡把那些內容全部拿掉，改成讀一份設定檔。

影片在 YouTube 頻道 [TackyTechy](https://www.youtube.com/@TackyTechy)，完整步驟的文章在 [tacky-studio.ai](https://tacky-studio.ai)。影片和文章上線後，這裡會換成直接的連結。

## 先看這裡

- 這是我個人的專案，不是 Google 或 Meta 的官方工具，也和我任職的公司無關。
- 程式照原樣提供，沒有保固。它會用你的身分連到你的廣告帳戶，用之前請先把程式看過，或請 AI 幫你看過。
- 兩支程式建出來的活動、廣告群組（廣告組合）、廣告都是**暫停**的。要不要打開、花多少錢，由你自己到後台決定。
- 我比較建議的用法：照 [八段指令](八段指令.md) 請 AI 依你的企劃寫一支你自己的程式，這裡的程式拿來對照「AI 寫出來大概長怎樣、該有哪些保護」。想直接用也可以，填好設定檔就能跑。

## 資料夾裡有什麼

| 檔案 | 用途 |
| --- | --- |
| `八段指令.md` | 影片裡的八段指令，【】換成自己的內容 |
| `google/google_ads.py` | 建一檔 Google 搜尋廣告 |
| `google/campaign.example.json` | Google 的設定檔範例 |
| `meta/meta_ads.py` | 建一檔 Meta 流量廣告（Facebook＋Instagram） |
| `meta/campaign.example.json` | Meta 的設定檔範例 |
| `meta/存Meta權杖.command` | 把剪貼簿裡的權杖存進電腦（Mac，點兩下） |
| `meta/test_meta_ads.py` | 不連線的檢查，用假的 Meta 回覆把流程跑一遍 |
| `meta/images/` | 放你的廣告圖 |

## 需要準備什麼

- Python 3.11 以上。不用另外安裝任何套件。
- 我只在 Mac 上跑過。Meta 那支用到 Windows 沒有的功能，在 Windows 不能直接跑。
- **Google**：照第一段指令接好官方工具之後，電腦裡會有一份授權檔（預設在 `~/.config/my-google-ads/`），Google Cloud 專案的權限等級要是「探索」（Explorer）以上。
- **Meta**：
  - 你的 Meta 應用程式已經按過「發佈」。
  - 權杖存在 `~/.config/my-meta-ads/token`（複製權杖後，點兩下 `存Meta權杖.command`）。
  - 投給台灣：廣告帳戶要先完成廣告主驗證，而且帳戶裡至少有一個申報過受益人和出資者的廣告組合。程式會沿用最近那一組，不會自己填。

## Google：怎麼用

```bash
cd google
cp campaign.example.json campaign.json
```

打開 `campaign.json`，換成你自己的帳戶、預算、日期、關鍵字和文案。然後照順序跑：

| 順序 | 指令 | 做什麼 | 會不會動到帳戶 |
| --- | --- | --- | --- |
| 1 | `python3 google_ads.py preview` | 在本機列出會送出的每一項設定 | 不連線 |
| 2 | `python3 google_ads.py inspect` | 核對帳戶名稱、幣別、時區，列出地區代碼和轉換設定 | 只讀取 |
| 3 | `python3 google_ads.py validate` | 送給 Google 檢查一遍，不建立 | 只驗證 |
| 4 | `python3 google_ads.py create 可以建` | 建立，全部暫停 | **會新增** |
| 5 | `python3 google_ads.py verify` | 讀回剛建的活動，跟設定逐項比對，寫成 `建立核對表.md` | 只讀取 |

設定檔的重點欄位：

| 欄位 | 說明 |
| --- | --- |
| `account.customer_id` | 你的 Google Ads 帳戶編號，10 碼 |
| `account.name`、`currency`、`time_zone` | 要跟帳戶實際的完全一樣，不一樣程式會停 |
| `campaign.total_budget` | 整檔的總預算（不是每日預算） |
| `campaign.include_locations`、`exclude_locations` | 地區代碼，用 `inspect` 查。`2158` 是台灣 |
| `campaign.banned_words` | 文案裡不能出現的說法，出現就停 |
| `shared_headlines`、`shared_descriptions` | 每個群組都會用的標題和說明 |
| `ad_groups[].keywords` | `[完全比對]` 或 `"詞組比對"`，不收其他寫法 |

## Meta：怎麼用

```bash
cd meta
cp campaign.example.json campaign.json
```

把廣告圖放進 `images/`，再打開 `campaign.json` 換成自己的內容。然後照順序跑：

| 順序 | 指令 | 做什麼 | 會不會動到帳戶 |
| --- | --- | --- | --- |
| 1 | `python3 meta_ads.py --preview` | 在本機列出會送出的設定 | 不連線 |
| 2 | `python3 meta_ads.py` | 核對帳戶和粉專，請 Meta 檢查廣告組合，不建立 | 只讀取＋只驗證 |
| 3 | `python3 meta_ads.py --create` | 會請你輸入「可以建」，然後建立，全部暫停 | **會新增** |
| 4 | `python3 meta_ads.py --verify` | 讀回剛建的東西逐項比對，並確認花費是 0 | 只讀取 |

第 3 步的順序是：上傳圖片 → 請 Meta 檢查素材和廣告 → 全部通過才建活動、廣告組合、素材、廣告。圖片沒有「只檢查」的模式，所以會先傳。

如果圖片傳完之後卡在檢查（例如應用程式還沒發佈、台灣的申報沒過），把原因處理好，再跑 `python3 meta_ads.py --resume`，它會從卡住的地方接著做，不會重傳圖片。

設定檔的重點欄位：

| 欄位 | 說明 |
| --- | --- |
| `account.name`、`page_name`、`instagram_username` | 用完整名稱比對，必須剛好找到一筆 |
| `adset.lifetime_budget` | 整檔的總預算。台幣填「元」。其他幣別的單位我沒測過，請先查 Meta 的文件 |
| `adset.exclude_regions` | 要排除的地區。`key` 是 Meta 的地區代碼，程式會先查證代碼沒有變 |
| `images`、`feed_image`、`story_image` | 動態消息用哪張圖、限時動態用哪張圖 |
| `ads[]` | 每一則廣告的名稱、主要文字和連結。標題和說明是共用的 |

## 這兩支程式做了哪些保護

影片裡講的「七句話」，在程式裡是這樣做到的：

| 七句話 | 程式怎麼做 |
| --- | --- |
| 照哪一份企劃做 | 只讀 `campaign.json`，程式裡沒有任何文案或數字 |
| 只准動哪裡 | 先用名稱、幣別、時區確認是你指定的帳戶；只送「新增」，沒有修改和刪除；發現同名活動就停 |
| 密鑰不要印出來 | 權杖和授權檔都從你電腦裡的檔案讀；錯誤只印代碼，不印原始回應 |
| 先試跑 | Google 用 `validateOnly`，Meta 用 `validate_only`，先請平台檢查，什麼都不建 |
| 我說「可以建」才建，全部暫停 | Google 要在指令後面打「可以建」，而且設定必須跟通過檢查的那份一模一樣；Meta 要在終端機親手輸入「可以建」。狀態一律是暫停，不是暫停的請求送不出去 |
| 建完讀回來核對 | `verify`／`--verify` 把建好的東西讀回來，跟設定逐項比 |
| 卡住就停下來 | 任何錯誤都直接停，不自動重試；送出前先記一筆，斷線也不會重複建出第二檔 |

## 我測過什麼、沒測過什麼

**Google**

- 用我 2026 年 12 月 22 日實際建成的那一檔來比對：通用版產生的 49 項設定，跟當時的程式逐項相同。
- 用通用版的 `verify` 把那一檔讀回來，71 項裡 70 項相符，剩下 1 項是請你自己確認的轉換設定；`inspect` 也跑過。這兩個只讀取。
- 通用版本身沒有再建一檔新的廣告。

**Meta**

- 用我 2026 年 12 月 16 日實際建成的那一檔來比對：通用版組出來的活動、廣告組合、素材、廣告內容，跟當時的程式相同。這是不連線的比對。
- 流程用假的 Meta 回覆跑過（`python3 -m unittest test_meta_ads`）：試跑不會寫入、建立的順序、全部暫停、斷線不重複建立、卡住後接續、讀回核對。
- **通用版沒有對真的 Meta 完整跑過。** 只連過一次：2026 年 12 月 25 日拿一張過期的權杖跑只驗證，程式在第一步「比對廣告帳戶」就停下來，提示權杖過期，沒有留下任何紀錄檔。
- 只驗證、建立、`--resume`、`--verify` 都還沒有用有效的權杖對真的 Meta 跑過。其中 `--resume` 和 `--verify` 是整理時改寫的，只做過上面的離線檢查。第一次用請先跑只驗證，確認每一步的輸出都合理再往下。
- 台灣以外的投放、台幣以外的幣別，都沒有實測過。

## 已知的限制

- Google 只做搜尋廣告，出價固定是「盡量爭取轉換」，廣告是回應式搜尋廣告。
- Meta 只做「流量」目標、單張圖片，版位是 Facebook 和 Instagram 的動態消息與限時動態，關閉自動擴大受眾。
- 兩個平台的 API 都會改版（程式寫的是 Google Ads API v26、Meta Marketing API v27.0）。跑不動的時候，把錯誤貼給 AI，用第八段指令問它。
- Meta 的權杖會過期，我那張大概一個半小時。過期就再拿一次。
- 這些程式只把廣告建好、停在暫停。廣告審核、轉換追蹤、成效怎麼看，都要你自己確認。

## 請不要上傳這些東西

`campaign.json`、`.created.jsonl`、`.create-once`、`建立核對表.md` 裡面有你的帳戶名稱、帳戶編號或廣告編號。`.gitignore` 已經把它們排除了。權杖和授權檔請留在 `~/.config/` 底下，不要放進這個資料夾，也不要貼給 AI。

## 授權

採用 [MIT 授權](LICENSE)：可以自由使用、修改、再散布，請保留授權聲明。程式照原樣提供，不負任何保固責任。
