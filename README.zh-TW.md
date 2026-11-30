# FleetGuard v3.2

[English](README.md) · [简体中文](README.zh-CN.md) · **繁體中文**

[個人網站專案介紹](https://tods-notes.netlify.app/projects/fleetguard/) · [專案說明 PDF](docs/submission/project-description.pdf) · [驗證報告 PDF](docs/submission/validation-results.pdf) · [參賽提交清單](docs/submission/REVIEW-CHECKLIST.md)

## 專案概覽

FleetGuard 是為 CONFIGURE 2026 黑客松 **Fleet Management and Tracking（車隊管理與追蹤）** 賽題開發的調度系統。調度員可在同一個工作台檢視車輛定位與油量、安排各段運輸，並比對訂單的預計與實際進度。v3.2 的參賽情境包含 **5 輛模擬卡車、8 個站點和 2 筆訂單**。[專案簡介](docs/submission/PROJECT.md)

## 要解決的問題

一輛車油量不足、一條道路封閉，或一處裝卸月台暫停使用，都可能拖延接駁與最終交付。調度員需要找出受影響的訂單、確認還剩多少時間，並判斷哪些車輛、路線與月台仍能讓貨物準時抵達。

## 解決方式

FleetGuard 先檢查遙測資料，再把可信的 GPS 定位與油量讀值，和訂單、車輛及月台的狀態變更一併交給規劃服務。Worker 重新排定剩餘行程，Simulator 確認可執行的計畫版本，並回報出發、轉運和交付時間。儀表板並列顯示原訂時間與模擬中實際發生的時間。

## 在本機執行示範

在儲存庫根目錄中使用 Python 3.12 以上版本執行下列指令。本機示範可直接啟動，無須設定 Kafka broker、Docker 或第三方 API 金鑰。

**Linux 與 macOS**

```sh
FLEET_MODE=demo FLEET_SIMULATION=1 python3 server.py
```

**Windows PowerShell**

```powershell
$env:FLEET_MODE = 'demo'
$env:FLEET_SIMULATION = '1'
python server.py
```

開啟 Simulation 工作區。在初始暫停狀態下，從 **Scenario controls → Change vehicle fuel** 將 `TRUCK_003` 的油量設為 **2%**。此時 `ORDER_001` 的末段運輸會改由 `TRUCK_004` 接手，計畫也會從第 1 版更新為第 2 版。按 **Advance 5 min** 或 **Resume**，即可觀察後續執行過程。[開啟本機 Simulation](http://127.0.0.1:3000/#simulation)

## 六個工作區

| 工作區 | 可查看的內容 |
| --- | --- |
| **Simulation** | 依訂單查看已行駛的軌跡、後續計畫、候選路線與空車調度。比較預定與實際進度，也可設定突發狀況。 |
| **Optimization** | 比較調度策略與不同版本的計畫，檢視車輛及月台排程，以及油耗和交付時間之間的取捨。 |
| **Fleet overview** | 選取或追蹤一輛車，查看最新位置、車速、油量、行進方向及已回報的感測器讀值。 |
| **Dispatch** | 依地理圍欄建立任務，記錄營運人員如何確認、指派和結束警示案件。 |
| **Operations** | 檢視 GPS 品質、風險因素、警示、車輛利用率、行程，以及標明資料來源的遙測趨勢。 |
| **Replay** | 拖曳歷史軌跡的時間軸，同步查看車速、油量、狀態和事件標記。 |

## 系統架構

![FleetGuard 的模擬器、規劃服務和儀表板透過四個 Kafka 主題交換資料](docs/submission/architecture.png)

| 服務 | 主要職責 |
| --- | --- |
| **Simulator** | 執行指定模擬場次的計畫，發布原始遙測，回傳計畫確認訊息與各段運輸的執行進度。 |
| **Worker** | 將遙測轉為一致格式並檢查資料品質，在車況、訂單或資源狀態改變後重新計算可行計畫。 |
| **Dashboard** | 讀取標準化遙測和計畫快照，在六個工作區中呈現車隊狀態。 |

## Condense 整合

| Kafka 主題 | 服務與執行設定 |
| --- | --- |
| 原始遙測 | Simulator 的 `KAFKA_SIMULATION_TELEMETRY_TOPIC` → Worker 的 `KAFKA_INPUT_TOPIC`。 |
| 標準化遙測 | Worker 的 `KAFKA_OUTPUT_TOPIC` → Dashboard 的 `KAFKA_INPUT_TOPIC`。 |
| 業務與執行事件 | `KAFKA_OPTIMIZATION_EVENT_TOPIC` 傳送調度員操作、各階段的執行進度，以及計畫確認訊息。 |
| 規劃結果 | Worker 將結果發布至 `KAFKA_OPTIMIZATION_RESULT_TOPIC`，由 Simulator 與 Dashboard 訂閱。 |

託管沙箱的紀錄顯示，三個服務已成功啟動，模擬器也已發布原始遙測。完整的託管回饋流程仍待驗證。本機迴路測試已透過 Kafka 協定串接 Simulator、Worker 和 Dashboard。

## 聯合最佳化

規劃器比較固定用車、動態指派及聯合安排路線與排程的策略。計算時會檢查載重、燃油儲備、道路可用性、交付時段及月台占用情形。重新規劃時會保留已完成的運輸階段與已承諾的安排，再分配剩餘工作。每版計畫都列出資源配置、預估油耗、抵達時間，以及導致無法派車的限制條件。

## 部署與設定

在同一個原始碼版本中，分別以 `condense/simulator/Dockerfile`、`condense/Dockerfile` 和 `cloud/Dockerfile` 建置三個服務。三者共用一組 `FLEET_SIMULATION_RUN_ID` 和四個已授權的 Kafka 主題，分別設定消費者群組與可寫入的狀態儲存路徑。Worker 須設定 `FLEET_OPTIMIZATION_MODE=simulation`。託管儀表板以 `FLEET_OPTIMIZATION_TOKEN` 控制存取權限。如果已授權的調度員需要提交操作事件，請啟用 `FLEET_SIMULATION_WRITE=1`。[環境變數、分階段部署與回復程序（簡體中文）](docs/V3.2-EXECUTION.zh-CN.md)

## 驗證與效能基準

![FleetGuard v3.2 的本機驗證與效能基準結果](docs/submission/validation.png)

| 檢查項目 | 本機結果 |
| --- | --- |
| 迴歸測試 | **115 項測試通過**。 |
| 參賽模擬情境 | 兩筆訂單均完成交付。油量降至 2% 時觸發車輛改派，封閉所選道路後觸發改道。 |
| Kafka 迴路測試 | 儀表板顯示五輛車、出發紀錄、2% 油量更新，以及第 1、2 版計畫的確認訊息。 |
| 固定亂數種子的基準測試 | **24 組中有 16 組**找到可行計畫，**51 次交付中有 35 次**準時，兩項數據皆與對照版本相同。在一次本機配對測量中，規劃耗時的第 95 百分位數（p95）在基準版為 **641 ms**，在 v3.2 為 **771 ms**。 |

```sh
python3 -m pip install -r condense/requirements.txt
python3 -m unittest discover -s tests -v
python3 -m scripts.verify_simulation_stream
python3 -m scripts.benchmark --json
```

[五組可重現的實驗及驗證範圍（英文）](docs/V3.2-EXECUTION.md#verify-and-reproduce) · [48 項驗收紀錄（簡體中文）](docs/V3.2-EXECUTION.zh-CN.md#48-项验收台账) · [儲存庫安全檢查（英文）](docs/submission/SECURITY.md)

## 已知限制

- 內建車隊、道路幾何與感測器讀值來自模擬，地圖底圖提供地理背景。若要查詢 OpenRouteService 的實際重型車輛路線，需設定車型參數與憑證，另行驗證。
- 基準測試涵蓋 24 組固定亂數種子的情境，規劃耗時反映這組案例與本機執行環境。
- Condense 託管環境中的完整執行與回饋流程仍待驗證。可透過本機示範及 Kafka 迴路測試重現已驗證的行為。

## 授權

本專案採用 MIT 授權。[授權條款](LICENSE) · [第三方元件與資料來源](docs/submission/THIRD-PARTY.md)
