# 技術規格

狀態為實作前草案。核心架構依 Notion 2026-12-20 決議。下列 API 形狀、欄位驗證、快照識別與儲存行為是 PoC 提案，定稿條件見[實作計畫](plan.md)。

## 資料流與 Python 介面

```mermaid
flowchart LR
    A[JSONL File Reader] --> D[Source Adapter]
    B[Langfuse Selector] --> C[Observation Reader]
    C --> D
    D --> E[Canonical Trace List]
    E --> F[Evaluation / Evolution]
    E -->|呼叫端選擇保存| G[Local File / Shared API]
    G --> H[Versioned Snapshot Retrieval]
    H --> F
```

| 介面草案 | 契約 |
| --- | --- |
| `selector.select(query) -> SelectionPage` | Langfuse 查詢條件、排序、limit、cursor，回傳 Trace References 與可續查 cursor |
| `reader.read(ref) -> RawTrace` | 依來源與可用版本取得完整觀測集合或 JSONL 開口，記錄截斷與擷取資訊 |
| `normalize(raw) -> list[CanonicalTrace]` | 單一來源，統一清單回傳。合法空輸入回空清單。來源不可讀或 dialect 未知時回報明確錯誤 |
| `store.save(project_id, trace) -> TraceSnapshotRef` | 明確保存，每筆原子寫入。相同證據重試可重複取得同一參照 |
| `store.get(ref) / search(query) / export(query)` | 本機與 Remote API 共用版本、作用域與查詢語意。固定快照參照可回查當時證據 |

`RawTrace` 明示 `source_type`、`producer`、`format_version`、source ID 與原始參照。連線、讀取與正規化分開，避免 core 依賴 Langfuse 或 PostgreSQL。Batch 可由呼叫端逐筆組合，PoC 先驗證單筆契約與錯誤語意。

## Canonical Trace v0.1

| 區塊 | 內容與約束 |
| --- | --- |
| Envelope | `schema_version`、`trace_id`、context、input/output、spans、events、links、provenance、coverage。草案允許未知時間及缺失輸入／輸出，集合一律提供 |
| Context | `scope = run / session / unknown`、可得的 run/session IDs、producer、時間與執行狀態。執行狀態與評估分數分開 |
| Span | `span_id`、選用 parent、type、name、可得 sequence/timestamps、status、error、typed payload、attributes、provenance、coverage |
| Payload | AGENT 以 invocation 為單位。MODEL 記錄實際 Context、候選輸出、工具定義、參數及可得 usage。TOOL 記錄實際參數、結果、call ID、attempt 及定義或產物參照。MIDDLEWARE/WORKFLOW 記錄 State Change 與選用的完整狀態參照。RETRIEVAL、STEP、OTHER 以樣本確認細節 |
| Messages | role 與依序的 typed parts。支援 text、tool_call、tool_result、json、media_ref、other。保留呼叫 ID、候選輸出和未知結構 |
| Event / Link | Event 承載獨立的 error、retry、plan/state update、compaction 等語意。Link 保存有證據的因果、重試、委派或資料依賴。端點、方向和來源證據應可查驗 |
| Provenance | 來源、producer、原始 ID、來源格式與 Normalizer 版本、原始資料參照。可定位的 Span/Event/Link 證據標示 observed 或 derived |
| Coverage | Trace capability 摘要、Span 等級與 field exceptions。使用 complete、partial、unavailable、redacted、not_applicable。解析狀態獨立表示 parsed、partial 或 unparsed。未標註欄位的完整性保持未知 |

正規化採 Native Mapping、合法的 Explicit Semantic Declaration，再以 OTHER 或未解析事件保留未知結構。實作可用 Pydantic 驗證 typed payload 與引用。發現局部壞資料時保留其餘可驗證的內容，留下帶來源位置的診斷。未知外部 parent 可保留原始 reference 並標示關係不足。合法的跨 Trace link 與本機 span parent 分開驗證。排序只反映來源能支持的順序。重複更新依邊界與來源 ID 合併，時間、父子關係與因果只依可驗證的來源證據建立。

模型產生的 tool request、工具實際執行、下一次模型實際收到的 result 各自保存，透過可信 call ID 關聯。Full Context Snapshot 只保存實際送入模型的 Context。原始 payload 的未知片段可留存，已成功映射的內容由 Canonical 欄位與 provenance 表達。正常路徑不呼叫模型、Embedding 或 Agent。

## Langfuse 按需擷取

選取先回傳去重的 Trace Reference，再對所選 trace ID 擷取 observations。選取條件可能命中子 observation。Reader 仍需讀完該 Trace 的所有頁面與必要的 `io`、`model`、`usage`、`metadata` 等 field groups，依已部署 API 能力決定參數。查詢能力不足、頁面擷取中斷與資料缺欄均應可辨識，Score/Feedback 條件待 API PoC。

批次 provenance 提案包含 selection batch ID、查詢時間、查詢條件或版本、呼叫端理由。擷取時間及批次識別存於外層選取紀錄，避免影響同一輸入的正規化結果。

## 版本化儲存與證據

- **識別提案**。邏輯 `trace_id` 由有作用域的來源識別和可靠邊界穩定導出，保留原始識別。快照參照使用 `project_id + trace_id + snapshot_id`。每個 Snapshot 另外保存 schema 與 normalizer 版本。Span/Event 證據附其固定快照與對應 ID。
- **寫入提案**。以穩定序列化的 Canonical payload 和版本識別辨認等價快照。相同寫入具冪等性。內容、設定造成的輸出或版本變更建立新快照。使用者查詢或選取時間獨立保存。已引用的快照可繼續依原 ID 讀取，依核准的資料保留政策管理生命週期。
- **Local File**。每個快照一個 Canonical JSON。PoC 驗證同目錄原子發布、並行寫入與中斷恢復，避免讀者取得半成品。
- **PostgreSQL**。每個 Trace 快照一列 JSONB，加 project/source/version/status、來源時間與入庫時間等查詢欄位。以唯一鍵驗證並行重試。索引依 project/source/time 查詢負載與量測定稿。
- **Remote API**。在服務端對 get、search/list 與 export 執行 project 授權。客戶端使用固定快照參照。Production 寫入前確認允許保存的欄位、遮蔽、專案隔離與 retention，包含未知 payload 及原始參照。

## Auto-Tuning 銜接

上層 bridge 把 Canonical Trace、任務資料與 Harness 證據組成 Auto-Tuning 的歷史 JSONL。既有 `load_history` 驗證 `task_id`、`task_sha256`、`harness_sha256`、`run_id`、`source.provider/ref`、`stdout` 及 `events`，要求同批 provider、一致 run ID、唯一 step IDs、唯一且相符的 `harness_loaded` 證據。來源不足時 bridge 回報不可匯入的原因。PoC 用現有 loader 驗證真實輸出，並保存原始快照參照。Agent Evaluation 的可呼叫介面另待確認。

來源 [Notion §3–7](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)、[Auto-Tuning 歷史載入器](https://github.com/oachan/agent-auto-tuning-sdk/blob/main/agent_auto_tuning/runtime/history.py)。
