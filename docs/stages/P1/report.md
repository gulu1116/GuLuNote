# P1 基础服务

已实现 FastAPI、MySQL/Alembic、配置、请求来源检查、短事务串行写入、幂等回执、连续 changes、任务领取/续租/发布隔离、原生启动器及 Compose 配置。

实际运行：MySQL 8.4.6；pytest tests/test_runtime.py：3 passed。覆盖八个并发同操作请求仅一次副作用、失败回滚、过期 worker 拒绝发布、Host/Origin/CSRF 拒绝。

未验证/未完成：Compose 运行（环境无 Docker）；前端完整生成类型和业务接入随 P2 推进；尚未完成所有 P1 门禁。允许推进不依赖这些项的业务开发，不标全阶段通过。

提交：以 git log --grep='feat(P1)' 定位本报告同提交；P0 为 298853f。
