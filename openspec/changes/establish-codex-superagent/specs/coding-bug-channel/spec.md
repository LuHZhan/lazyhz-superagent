# CODING BUG 首轮信道

首轮验收使用一张现有的真实 BUG。用户从 CODING 发起任务，在 localhost 补充材料，并在同一个 Task 中看到 Worker 使用答复继续排查。

## ADDED Requirements

### Requirement: 受理本人发出的指令

SA SHALL 监听一个指定的 CODING 项目，按账号 ID 核对评论作者和 BUG 处理人。只有本人账号 `CODING_AUTHOR_ID` 可以发出有效指令。`CODING_ASSIGNEE_IDS` 须包含本人，去重后允许 1～2 个处理人 ID。SA SHALL 保留评论 ID 和受理时的指令正文。

#### Scenario: 本人从开放 BUG 发起任务

- GIVEN SA 已开始监听，BUG 开放且处理人在范围内
- WHEN 本人发表以独立口令 `@SA` 开头、后接任务内容的评论
- THEN SA 受理指令，在 localhost 显示关联该 BUG 的 Task。其他人发表相同正文不会触发任务。

#### Scenario: 在运行中调整账号范围

- GIVEN 账号通过项目根目录的 `.env.local` 配置，本人同时是唯一处理人
- WHEN 用户在文件中将另一名成员加入处理人名单
- THEN 从下一次轮询开始，两名成员名下的 BUG 都可进入筛选，仍只有本人发表的指令可以受理。同一轮扫描全程使用同一组账号配置。
- AND 若处理人名单为空、超过两人或缺少本人，本轮跳过扫描并显示配置错误。修正后在后续轮询重试。进程中非空的同名环境变量优先于文件值。

#### Scenario: 受理时 BUG 已经关闭

- WHEN SA 收到符合身份和口令条件的指令，发现 BUG 已关闭
- THEN 面板记录「受理前 BUG 已关闭」，跳过 Worker 执行。重新打开后，由本人发表一条新指令。

#### Scenario: Router 正在判断上一条指令

- GIVEN 第一条指令已持久受理，Router 尚未返回决定
- WHEN CODING 轮询发现第二条合格指令
- THEN SA 可先持久受理第二条指令。若后台此时重启，保留的指令会继续排队分派。

### Requirement: 离线补读与重复处理

SA SHALL 保存项目首次监听时间，并按来源实例及评论 ID 去重。

#### Scenario: 首次启动与重启

- GIVEN 本人在首次监听前、后台离线期间各发表了一条指令，恢复时 BUG 仍在监听范围内
- WHEN SA 重启并再次轮询同一批评论
- THEN 只受理离线期间的那条指令一次。随后编辑已受理的评论仍沿用原指令。

### Requirement: 在原任务续办

SA SHALL 在 localhost 保存 Worker 提出的问题和用户答复，根据问题 ID 将答复投递至原 Task 的 Assignment 和 Session。

#### Scenario: 用户在后台重启后答复

- GIVEN Worker 已在 localhost 提问，随后 SA 后台重启
- WHEN 用户在原 Task 下回答该问题
- THEN 原 Worker 恢复同一 Session，使用这条答复继续处理。重复提交答复不会触发第二次执行。

#### Scenario: 任务暂停时仍有待答问题

- GIVEN SA 已保存 Worker 的问题，随后 BUG 状态或处理人变化导致 Task 暂停
- WHEN 用户在原问题下作答
- THEN SA 保存答复和暂停原因，待任务满足恢复条件后再将材料交给 Worker。

#### Scenario: 后续输入归入待核对的任务

- GIVEN 原 Task 上一回合的投递结果尚待核对
- WHEN Router 将一条新指令归入该 Task
- THEN SA 保存新指令和原回合引用。取得原回合的完成证据后，根据任务状态安排下一次执行；证据不足时继续显示「待核对」。

本轮验收至 Worker 在本地使用答复继续排查为止。源渠道问答、修改代码、推送分支和创建 MR 在后续阶段验收。
