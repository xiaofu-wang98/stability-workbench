# 协作规则

先阅读 README.md、ARCHITECTURE.md、docs/主要规则.md 和 docs/脚本职责.md。
保留当前页面布局。修改 `frontend/workbench` 后运行该目录的 `npm run typecheck` 和 `npm run build`。
原始文件、raw_json和正式版本不可覆盖。人工编辑仅保存工作副本/明确结果草稿，必须保留来源、权限、预览指纹、revision、幂等和事务回滚。
不增加项目号、表名、坐标业务白名单。测试只使用临时目录或outputs副本，不操作日常data目录。
不要提交data、原始Office业务文件、.venv、密钥、缓存或验收输出。删除只限本仓库明确无用文件，保留必需业务回归。
修改 `frontend/workbench/` 界面时必须遵循根目录 `DESIGN.md` 中的桌面宽屏视觉规范与测试零回归红线。
