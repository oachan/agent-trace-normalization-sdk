# Agent Trace Normalization SDK

Python SDK，將 Deep Agents、OpenCode、Codex Exec 和 Langfuse 的執行證據轉成版本化的 Canonical Trace，供 Agent Evaluation、Harness² 與 WikiSkill 共用。

目前為實作前設計。MVP 從實際樣本驗證 Run-first 切分、跨來源語意及資料覆蓋度，再驗證本機與 PostgreSQL 的證據讀取。

| 文件 | 內容 |
| --- | --- |
| [實作意圖](docs/intent.md) | 問題、範圍、下游責任與成功條件 |
| [技術規格](docs/spec.md) | Canonical v0.1、Python 介面、選取、儲存與證據版本 |
| [來源映射](docs/field-mapping.md) | 來源欄位、Run 邊界、型別、Provenance、Coverage 與待驗證規則 |
| [實作計畫](docs/plan.md) | 可驗收切片、樣本矩陣、效能量測與規格追溯 |

來源為 2026-12-20 更新的 Notion 設計。[Agent Trace Normalization SDK｜Trace Selection、標準化與共用儲存設計](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)
