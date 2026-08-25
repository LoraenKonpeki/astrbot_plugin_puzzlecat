# AstrBot PuzzleCat 插件

通过 `/pc help` 查看命令，`/pc help detail` 可查看逐条用法和筛选参数。`/pc login` 只能在私聊中使用，插件将 PuzzleCat 的访问令牌和刷新令牌按 QQ 发送者加密保存于 `data/`，不会保存 PuzzleCat 密码。

谜题搜索接受 PuzzleCat 前端同名的 `key=value` 参数。默认搜索热门且未通过的谜题；`/pc puzzle <序号>` 可以打开最近一次列表中的题目，详情后一小时内可用 `/pc answer <答案>` 提交。

支持 LLM 工具调用的模型可以只读地搜索谜题、随机选题、查看题目/Hunt/活动/Plog 详情，以及查询公开用户资料。登录、登出、答题和个人资料仍需显式使用 `/pc` 命令。
