# 技術規格

本文件描述 SDK v0.2 API 與 Canonical Trace v0.1。來源版本與正式環境的驗收進度見[實作計畫](plan.md)。

## 資料流與 Python 介面

```mermaid
flowchart LR
    J[Deep Agents with CallbackHandler] --> B
    A[JSONL File Reader] --> D[Source Adapter]
    B[Langfuse] --> C[Official SDK in the application]
    C --> D
    D --> E[Canonical Trace List]
    E --> F[Evaluation / Evolution]
    E -->|呼叫端選擇保存| G[Local File / Shared API]
    G --> H[Versioned Snapshot Retrieval]
    H --> F
```

| Python 介面 | 契約 |
| --- | --- |
| `LangfuseTraceNormalizer(client=..., producer=..., namespace=...).normalize_trace(trace_id)` | 採用既有官方 client，以單一已知 Trace ID 讀完 Observations v2 分頁後正規化 |
| `normalize_langfuse_observations(observations, ...) -> list[CanonicalTrace]` | 接收單一 Trace 的官方 SDK observation models 或原始 JSON objects，保留來源識別及完整性 |
| `JsonlTraceNormalizer(source_type=..., producer=..., namespace=...).normalize_trace(path, trace_id=...)` | 初始化時選定 JSONL 來源格式，每次處理一個檔案並保存可得的擷取證據 |
| `read_jsonl(path, ...) -> RawTrace` | 供直接檢查 `RawTrace` 或指定原始格式版本的讀檔介面 |
| `normalize(raw) -> list[CanonicalTrace]` | 單一來源，統一清單回傳。合法空輸入回空清單。來源不可讀或 dialect 未知時回報明確錯誤 |
| `store.save(project_id, trace) -> TraceSnapshotRef` | 明確保存，每筆原子寫入。相同證據重試可重複取得同一參照 |
| `store.get(ref) / search(query) / export(query)` | 本機與 Remote API 共用版本、作用域與查詢語意。固定快照參照可回查當時證據 |

`RawTrace` 明示 `source_type`、`producer`、`format_version`、source namespace 與 ID，並可記錄原始參照及 runtime `source_version`。連線、讀取與正規化分開，Batch 由呼叫端逐筆組合。未知 dialect 與完全無法讀取的來源回報 `SourceError`。

## Canonical Trace v0.1

| 區塊 | 內容與約束 |
| --- | --- |
| Envelope | `schema_version`、`trace_id`、context、input/output、spans、events、links、provenance、coverage。草案允許未知時間及缺失輸入／輸出，集合一律提供 |
| Context | `scope = run / session / unknown`、可得的 run/session IDs、producer、時間與執行狀態。執行狀態與評估分數分開 |
| Span | `span_id`、選用 parent、type、name、可得 sequence/timestamps、status、error、typed payload、attributes、provenance、coverage |
| Payload | AGENT 以 invocation 為單位。MODEL 記錄實際 Context、候選輸出、工具定義、參數及可得 usage。TOOL 記錄實際參數、結果、call ID、attempt 及定義或產物參照。MIDDLEWARE/WORKFLOW 記錄 State Change 與選用的完整狀態參照。RETRIEVAL、STEP、OTHER 以樣本確認細節 |
| Messages | role 與依序的 typed parts。支援 text、tool_call、tool_result、json、media_ref、other。保留呼叫 ID、候選輸出和未知結構 |
| Event / Link | Event 承載獨立的 error、retry、plan/state update、compaction 等語意。Link 由依賴者指向依據，例如工具執行指向唯一帶相同 call ID 的請求 Model Span，消費結果的 Model Span 指向 Tool Span。跨 Trace link 使用 canonical ID，Codex 明示的外部 Thread 使用有來源作用域的 session anchor |
| Provenance | 來源、producer、原始 ID、來源格式與 Normalizer 版本、原始資料參照。可定位的 Span/Event/Link 證據標示 observed 或 derived |
| Coverage | Trace capability 摘要、Span 等級與 field exceptions。使用 complete、partial、unavailable、redacted、not_applicable。解析狀態獨立表示 parsed、partial 或 unparsed。未標註欄位的完整性保持未知 |

正規化採 Native Mapping、合法的 Explicit Semantic Declaration，再以 OTHER 或未解析事件保留未知結構。實作可用 Pydantic 驗證 typed payload 與引用。發現局部壞資料時保留其餘可驗證的內容，留下帶來源位置的診斷。未知外部 parent 可保留原始 reference 並標示關係不足。合法的跨 Trace link 與本機 span parent 分開驗證。排序只反映來源能支持的順序。重複更新依邊界與來源 ID 合併，時間、父子關係與因果只依可驗證的來源證據建立。

模型產生的 tool request、工具實際執行、下一次模型實際收到的 result 各自保存，透過可信 call ID 關聯。Full Context Snapshot 只保存實際送入模型的 Context。原始 payload 的未知片段可留存，已成功映射的內容由 Canonical 欄位與 provenance 表達。正常路徑不呼叫模型、Embedding 或 Agent。

## Langfuse 輸入

Deep Agents 以官方 `langfuse.langchain.CallbackHandler` 接入既有 `invoke` 或 `ainvoke` 的 `config["callbacks"]`。資料可查詢後，應用程式使用 `langfuse.api.observations.get_many(...)` 設定篩選條件、分頁及選取 Trace。等待資料可用、錯誤重試、評分查詢及 Trace 選取也由應用程式與官方 SDK 負責。 [官方 SDK 查詢文件](https://langfuse.com/docs/api-and-data-platform/features/query-via-sdk)

已知 Trace ID 時，`LangfuseTraceNormalizer` 透過既有 client 請求所需欄位並一路讀到 cursor 結束。分頁失敗會回報錯誤。初始化使用 `TraceProducer` enum，`namespace` 在 Canonical Trace 內沿用 `source_namespace` 欄位。呼叫端自行讀取時，可使用 `normalize_langfuse_observations()` 並在取得整條 Trace 後明示 `complete=True`。介面會驗證 observations 的來源 Trace ID。既有 v1 資料可用 `api_version="1"` 明示格式。

Langfuse 可能用 `CHAIN` 表示根 Agent。Normalizer 使用 Deep Agents 整合標記、LangChain root 標記和來源根關係辨認執行。Canonical Trace 保存 callback 提供的 graph state 作為根輸出。

## 版本化儲存與證據

- **識別**。邏輯 `trace_id` 由有作用域的來源識別和可靠邊界穩定導出，保留原始識別。快照參照使用 `project_id + trace_id + snapshot_id`。每個 Snapshot 另外保存 schema 與 normalizer 版本。Span/Event 證據附其固定快照與對應 ID。
- **寫入**。使用穩定序列化的 Canonical payload 識別等價快照。相同寫入具冪等性。內容、設定造成的輸出或版本變更建立新快照。選取時間獨立保存。已引用的快照可繼續依原 ID 讀取，依核准的資料保留政策管理生命週期。
- **Local File**。每個快照一個 Canonical JSON。PoC 驗證同目錄原子發布、並行寫入與中斷恢復，避免讀者取得半成品。
- **PostgreSQL**。每個 Trace 快照一列 JSONB，加 project/source/version/status、來源時間與入庫時間等查詢欄位。以唯一鍵驗證並行重試。索引依 project/source/time 查詢負載與量測定稿。
- **Remote API**。在服務端對 get、search/list 與 export 執行 project 授權。客戶端使用固定快照參照。Production 寫入前確認允許保存的欄位、遮蔽、專案隔離與 retention，包含未知 payload 及原始參照。

## Auto-Tuning 銜接

上層 bridge 把 Canonical Trace、任務資料與 Harness 證據組成 Auto-Tuning 的歷史 JSONL。既有 `load_history` 驗證 `task_id`、`task_sha256`、`harness_sha256`、`run_id`、`source.provider/ref`、`stdout` 及 `events`，要求同批 provider、一致 run ID、唯一 step IDs、唯一且相符的 `harness_loaded` 證據。來源不足時 bridge 回報不可匯入的原因。PoC 用現有 loader 驗證真實輸出，並保存原始快照參照。Agent Evaluation 的可呼叫介面另待確認。

來源 [Notion §3–7](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)、[Auto-Tuning 歷史載入器](https://github.com/oachan/agent-auto-tuning-sdk/blob/main/agent_auto_tuning/runtime/history.py)。
