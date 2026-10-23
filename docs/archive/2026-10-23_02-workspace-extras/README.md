# 2026-10-23 / 02 工作区附属资料归档

本批将与当前运行无关的旧缓存和原交付工具移出活动目录。已有 `docs/` 内容保持原位原文；测试代码、测试样本、验收脚本及其配置也保持不变。

| 原位置 | 本批次内位置 | 用途 |
| --- | --- | --- |
| `.pytest_cache/` | `.pytest_cache/` | 旧 Python 测试缓存，仅作为本地历史资料保留 |
| `.ruff_cache/` | `.ruff_cache/` | 旧静态检查缓存，仅作为本地历史资料保留 |
| `scripts/frontend_patch.py` | [scripts/frontend_patch.py](scripts/frontend_patch.py) | 已停用的原交付累计补丁生成、核验工具 |

共移动 3 项、14 个文件，原始路径、大小与 SHA-256 见 [INDEX.json](INDEX.json)，验证结果见 [archive-check.json](archive-check.json)。缓存不加入 Git；补丁生成工具保留 Git 历史。该工具按原交付目录布局原文归档，日常构建和运行不需要执行。

活动工作区保留后端、前端、接口契约及样本、测试、启动和验收脚本、部署与构建配置、依赖、前端构建产物、许可证和运行说明。`.git/`、`.gitattributes` 继续用于版本管理。当前运行方式见 [项目 README](../../../README.md)。
