# 系统架构

```mermaid
flowchart LR
    User["浏览器"] --> Vue["Vue 工作台 /workbench/"]
    Vue --> API["FastAPI /api/v1"]
    API --> Workflow["来源核对、结果版本与研究表"]
    API --> Delivery["受控交付与版本比较"]
    API --> Scan["PDF 归档、页核对与条款登记"]
    Workflow --> SQLite["SQLite 当前结构"]
    Workflow --> Originals["冻结来源文件"]
    Delivery --> SQLite
    Delivery --> Exports["验证后保存的 Office / PNG 交付"]
    Scan --> Archive["按 SHA-256 归档的 PDF 与核对记录"]
    Scan -. "接入后" .-> OCR["公司 OCR API"]
```

## 运行边界

`start.py` 组合 SQLite `Store`、当前业务服务、FastAPI 和 Vite 产物。默认只监听回环地址。根路径跳转 `/workbench/`，前端哈希路由负责项目、研究表、导入、质量标准、CoA、扫描、趋势和交付。刷新时浏览器重新载入同一 Vue 应用，项目与导入来源等可恢复参数由 Vue 路由处理。

`api.py` 负责分发、请求校验、权限入口和 HTTP 错误转换。业务服务各自执行权限和写入前提检查。`Workflow` 负责项目配置、来源解析和候选编排。来源核对、整表提交、结果版本、研究表及交付按职责分在独立模块。

研究表在线编辑器属于当前 Vue 构建。`WorksheetEditor.vue` 处理编辑租约、应检格校验、本地草稿和结果保存。进入编辑时懒加载 `worksheet/mountWorksheet.js`，后者负责 Univer 表格交互和展示坐标转换。结果身份、采用与复核仍由服务端负责。

## 存储与一致性

| 位置 | 职责 |
| --- | --- |
| `history.sqlite` | 项目配置、来源索引、候选、正式结果版本、计划、审计、标准及交付索引。启用外键和 WAL |
| `sources/` | 冻结上传原件。读取和分发前按业务路径核验其 SHA-256 |
| `workflow-exports/` | 已生成交付、核验所需快照和关联文件 |
| `pdf-ocr/<sha256>/` | 扫描件原件、文件名、识别页及人工核对记录 |
| `src/stability_hub/schema.sql` | 当前结构、索引和触发器。初始化时一次性装载 |
| `src/stability_hub/data/platform_catalog_seed.json` | 平台检项及其受控别名，独立于项目与结果 |

事务变更通常检查 revision、明确的来源或记录范围、预览指纹和幂等键。原件、原始事实与结果版本各自保留。读结果和生成交付使用确定的快照范围。旧版 SQLite 在进入当前初始化、业务读取或写入之前由格式检查拒绝。备份及恢复应移动整个交付版数据目录所需的数据库和文件，详见 [部署运维](docs/部署运维与OCR接入.md)。
