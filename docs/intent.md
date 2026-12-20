# 實作意圖

## 問題與目標

開發環境的 JSONL 與正式環境的 Langfuse 各自使用不同的事件、識別與資料粒度。SDK 提供共同的資料契約，使下游能比對同一任務的執行證據，判斷哪些欄位足以評估，並回查已被引用的版本。

## MVP 範圍

- **N1｜契約與正規化**。Deep Agents 沿用原本的 Langfuse `CallbackHandler`。開發與正式環境採相同的 `config["callbacks"]` 呼叫方式。本 SDK 將呼叫端提供的 Langfuse observations 轉成 Canonical Trace，另支援 OpenCode Exec JSONL、Codex Exec JSONL 和既有 Canonical Event JSONL。每個 Run 有一個主要來源。
- **N2｜證據語意**。以根 Agent invocation 為優先分析粒度。採 Flat Span List、Typed Core、可擴充 attributes、Model Full Context Snapshot、Semantic Events、Links、Provenance 與 Coverage。來源局部缺失仍保留可用證據。
- **N3｜Langfuse 輸入**。呼叫端使用官方 Python SDK 執行選取、篩選、分頁和回讀，將單一 Trace 的 observation 集合及完整性資訊傳給正規化介面。
- **N4｜儲存與讀取**。呼叫端指定要保存的 Trace。Local File 供開發與實驗，PostgreSQL 供跨服務共用。下游經 Python 存取介面取得版本化證據。
- **N5｜下游與 PoC**。用同一任務的實際樣本驗證跨來源映射，再用 Agent Evaluation、Harness² 與 WikiSkill 的需求檢查可用性。

SDK 負責匯入、確定性轉換、驗證及已正規化快照的保存與讀取。Langfuse 來源查詢及回讀由官方 SDK 負責。Agent/Harness 執行、評分、Lesson 生成、排程與智慧選取、多來源融合、全量同步、CLI/UI、Replay Engine、OpenTelemetry Reader 及 Iterator 介面均列在 MVP 之外。OpenCode Session Export 與 Codex Session Rollout 排在 Phase 2。

## 成功條件

同一輸入、設定與版本可重現標準化結果。Run 邊界缺證時保留 session 或 unknown scope。下游可區分已觀測、未提供、截斷、遮蔽與未解析，並定位固定版本的 Span 或 Event。資料不足時，SDK 交付證據與 Coverage，評估與學習決策由下游負責。

規格依據見 [Notion §1–2、§7–8](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)。
