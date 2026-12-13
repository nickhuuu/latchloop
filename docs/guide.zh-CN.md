# Latchloop：工具已经执行，Agent 却没收到回执

这个实验要回答一个问题：人批准了 Agent 的发布草稿，工具写入成功后连接中断。重试时，怎么判断应该再写一次，还是取回上次的结果？

演示采用三组虚构版本变更。规划器只选择面向用户的条目，组合成待审批的发布草稿。它是确定性的规则组件，不调用模型，也不会向任何真实平台发布内容。这样每次可以重现同一个故障窗口。

## 三分钟运行

Python 3.11 以上。在项目目录里运行：

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes --only-binary=:all: -r requirements.txt
python -m latchloop serve
```

Windows PowerShell 可用 `.\.venv\Scripts\Activate.ps1` 激活，也能直接使用 `.\.venv\Scripts\python.exe` 来执行上面的安装和运行命令。

打开 [本地工作台](http://127.0.0.1:8789/)：

1. 点 **Prepare first draft**，再点 **Add detail**。草稿从第 1 版换成第 2 版。另一窗口之前看到的审批请求将失效。
2. 点 **Approve draft**。审批记录和待执行任务在同一事务里落盘，但此时尚未发布。
3. 点 **Post & interrupt**。右侧三个数字变为 **1 / 1 / 0**：尝试一次、工具已写一条、Agent 未收到回执。
4. 可以关闭并重新启动服务，只要沿用原数据目录。等四秒租约过期，点 **Recover run**。右侧变成 **2 / 1 / 1**。对照两端回执和稳定键，只有尝试次数增加。
5. 展开 **Event journal** 查看每次状态迁移。另起一个任务，先批准草稿，再选 **Fail before send**，对比发送前暂时失败与发送后回执丢失的差别。

浏览器用的是可控中断。若要复现真正的 HTTP 断响应，用命令：

```sh
python -m latchloop wire-demo
python -m latchloop compare --runs 100 --every 4
python -m unittest discover -s tests -v
```

第一条命令会在本机临时端口启动单独的工具进程。工具提交事务后，在写 HTTP 响应头之前关闭连接。客户端没有收到成功响应，重新加载运行时并以相同逻辑键重试，最后检查复用的是否确实为第一次的回执。租约时间在命令行实验中使用虚拟时钟，浏览器使用真实时间。

第二条命令中，两组各有 100 个运行，每隔 4 个中断一次，两组都报告 100 个任务完成。普通追加端写入 125 条，幂等端写入 100 条。关键是比较结果表，而不只是看任务成功率。[原始实验记录](sample-results.json)

## 适用边界

这不是任意 API 上的 exactly-once 保证。运行时允许重复投递；工具端必须能把稳定键、请求摘要和结果一起持久化。若工具没有这种能力，只能通过查询历史结果、对账或人工确认处理不确定状态。单机 SQLite 与匿名审批也不等于多租户生产系统。

[协议与代码](protocol.md) · [本机部署](deployment.md) · [设计讨论](design.zh-CN.md) · [上游依赖说明](../notices/README.md)
