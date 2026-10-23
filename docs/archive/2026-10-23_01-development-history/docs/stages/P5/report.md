# P5 离线与访问

实现：固定上界changes、目标核验、epoch拒绝；IndexedDB不可变outbox/发送者租约、自动重试、草稿身份隔离及取出入口；离线壳保留旧缓存；本机启动器和独立HTTPS LAN进程启停接口。

实测：累计10项MySQL测试通过。Chromium 131真实页面→API→MySQL保存通过；浏览器断网后修改、刷新、恢复草稿和重连落库通过。390×844手机视口通过，页面无未处理异常。证据browser.json、scripts/browser_acceptance.py。

模拟范围：手机仅视口模拟，不是实体手机；LAN证书和真实连接关闭尚未执行；跨标签页租约接管/配额耗尽故障注入尚未执行。未宣称完整P5通过。

实现决定：沿用已有idb封装，保留其数据库，不强制替换Dexie；原生用独立Uvicorn TLS进程提供可停止入口，P8将Compose候选配置改为同一supervisor容器内独立TLS listener（尚未运行验收）。现阶段离线重连逐个核验队列目标，changes接口已实现但浏览器增量失效消费仍待完善。

提交：git log --grep='feat(P5)'。
