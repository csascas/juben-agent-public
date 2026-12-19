# 人物关系板

## 路由与实现

- 单人路由：`/sessions/:sid/relations`
- 联机路由：`/rooms/:roomId/relations`
- 页面：`web/src/routes/session-relations.tsx`、`web/src/routes/room-relations.tsx`
- 画布：`web/src/components/relations/*`

关系板是当前真人玩家自己的推理工具，不是服务端生成的“标准人物关系”。
单人和联机房间使用同一套画布；联机关系板按账号私有，不与其他房间成员共享。

## 数据来源

```text
GET /api/v1/sessions/{sid}/relation-board
PUT /api/v1/sessions/{sid}/relation-board

GET /api/v1/rooms/{room_id}/relation-board
PUT /api/v1/rooms/{room_id}/relation-board
```

页面首次进入时读取完整关系板。节点移动、连线编辑、删除和字段修改先更新本地状态，
再通过约 800ms 的防抖保存整张关系板。`PUT` 必须携带当前 `expected_revision`；
服务端成功后把 `revision` 加一。

单人关系板保存在 `GameState`，并随会话清单和单机存档一起持久化。联机关系板按
账号保存在房间清单中，不进入共享房间存档。旧数据没有该字段时恢复为空关系板。

## 数据模型

节点代表人物，可以是已知角色，也可以是玩家创建的未知人物：

```text
id, player_id, label, aliases, note, position { x, y }
```

连线表达玩家自己的判断。同一对人物可以有多条连线：

```text
id, source_id, target_id, label, category, direction,
certainty, status, evidence, note
```

- `direction`：`forward`、`both`、`none`、`unknown`
- `certainty`：`confirmed`、`guess`、`rumor`
- `status`：`current`、`past`、`unknown`
- `category`：亲属、恋情、朋友、同事、敌对、债务、嫌疑或其他

## 结构与状态

- 左侧使用现有应用图标栏，在单人和联机房间中显示“关系图”入口。
- 中间是可缩放、平移和拖拽节点的自由画布。
- 右侧检查器编辑当前选中的节点或连线。
- 顶部显示保存状态，并提供新增人物、适配视图、撤销和重做。
- 空关系板显示一个明确的新增人物入口。
- 窄屏下检查器改为画布下方的可滚动区域，不能遮挡画布操作。

保存状态包括：`saved`、`saving`、`error`、`conflict`。

## 交互

- 双击画布空白处或点击工具栏新增人物节点。
- 从节点连接点拖到另一节点创建关系。
- 拖动节点只改变本地状态；拖动结束后触发防抖保存。
- 拖动期间保存响应不得覆盖当前画布；保存成功只更新 revision 和保存状态。
- 删除节点时同时删除所有关联连线。
- 选中节点或连线后，可在检查器修改全部字段。
- 支持框选多个节点并统一删除。
- 撤销/重做至少覆盖新增、删除、编辑、拖动和连线。
- “适配视图”把全部节点重新放入当前画布范围。

## 错误与边界

- `relation_board_revision_conflict`：保留本地内容，提示重新载入，禁止静默覆盖。
- `invalid_relation_board`：显示字段校验错误，不丢弃本地草稿。
- `session_not_found`：沿用全局会话错误处理。
- 网络失败：保留本地内容，显示可重试状态。

## 防剧透约束

- 服务端只存储玩家输入，不读取或返回隐藏人物关系。
- 第一版不调用 AI 自动补全，也不从线索或笔记自动生成关系。
- 单人关系板属于当前账号和当前会话；联机关系板属于当前账号和当前房间，
  不允许其他玩家读取。
