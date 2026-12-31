# 新豆瓣数据库设计

数据库课程大作业二 · PostgreSQL 14.24

## 设计摘要

系统以作品和用户为核心。电影、图书和音乐的公共属性存入 `works`，各品类的专有属性分别存入详情表。评分、短评和状态标记各自设置唯一约束，用户可以独立修改或删除这些记录。

外部评分按来源条目和导入批次保存。本站均分和排行榜只统计本站用户的有效评分。查询时先按作品汇总评分，再关联标签、署名和短评，避免多表连接造成重复计数。

PostgreSQL 的 `pj2` 模式包含 24 张表、109 个字段、32 条外键和 9 个视图。网站提供 10 部电影和 20 条外部短评。图书和音乐仅在隔离事务中完成扩展验证。

## 目录

| 章节 | 主要内容 |
| --- | --- |
| [1. 业务需求与实体关系](#business) | [需求分析](#needs) · [完整 ER 图](#er) · [作品](#catalog) · [社区](#community) · [来源](#source) |
| [2. 关系模式与规范化](#relations) | [关系模式](#schema) · [候选键](#keys) · [范式与拆表依据](#normal) |
| [3. 完整性约束与事务控制](#integrity) | [约束与触发器](#constraints) · [外键矩阵](#foreign-keys) · [导入](#import) · [权限](#roles) · [并发](#transactions) |
| [4. 本站评分与外部评分](#statistics) | [统计口径](#votes) · [多表连接与统计验证](#aggregation) |
| [5. 索引设计与查询性能](#indexes) | [索引清单](#index-list) · [执行计划](#plans) · [写入成本与查询复测](#cost) |
| [6. 数据字典](#dictionary) | [作品与分类](#t01) · [账号与社区](#t09) · [来源与观测](#t18) |
| [7. 实现与验证](#validation) | [SQL 脚本、实验入口与品类扩展](#evidence) |

<a id="business"></a>

## 1. 业务需求与实体关系

<a id="needs"></a>

### 业务需求与数据边界

#### 用户操作与业务规则

| 操作 | 需要保存的事实 | 关键规则与读取结果 |
| --- | --- | --- |
| 注册与登录 | 账号、口令哈希、登录会话 | 规范用户名唯一。一个人可有多个会话，退出可撤销当前或全部会话。 |
| 浏览与检索 | 作品、品类详情、署名与标签 | 游客和登录用户都可读有效电影。标题按字面搜索，多个标签取交集。 |
| 个人记录 | 用户与作品之间的标记、评分、短评 | 三种记录可独立存在。只能改删自己的记录，取消标记不撤销评分。 |
| 评分与榜单 | 每位用户对每部作品的当前评分 | 星级限 1 至 5 的整数。展示评分人数、均分和星级分布，暂无评分的作品不参与排名。 |
| 豆列与点赞 | 豆列、成员、推荐语和点赞人 | 列表可公开查看，只有所有者可编辑。同一部电影可进不同列表。 |
| 关注与动态 | 有方向的关注及事件发表时刻 | 禁止自关注。只读所关注用户的最近评分和短评，编辑不会置顶。 |
| 数据导入 | 外部身份、来源、批次和观测内容 | 可分辨同一条目的多次观测。外部人数和摘录不生成本站账号。 |

#### 作品标识与版本区分

每个可独立评分的发行版本都有唯一的 `work_id`。不同版本可能同名、同年发行，甚至由同一位导演执导。考虑到片名也可能修订，系统不对片名和年份的组合设置唯一约束。创作者同样允许重名。

电影页面只查询 `work_type = 'movie'` 的作品。评分、短评和标记均通过 `work_id` 关联作品，图书和音乐也沿用这三张表。

作品与对应的品类详情是一对一关系，草稿可以暂缺详情。用户与评分、用户与短评均为一对多关系。作品与标签、作品与创作者、豆列与作品之间的多对多关系由关联表表示。用户关注是有方向的自关联多对多关系，关注者和被关注者分别引用用户表。

#### 按作品检索与分页

片名搜索采用参数化查询，对用户输入的通配符进行转义。多标签筛选时，先将所选标签去重，再按作品编号分组，仅保留匹配全部标签的作品。总数查询与分页查询使用相同的筛选条件。确定当页作品编号后，再查询标签、署名和评分。

<a id="er"></a>

### 全局实体关系图

[查看矢量全图](diagrams/final/er-all.svg) · [交互式 ER 图](diagrams/final/ER.html)（下载仓库后在浏览器中打开）

框内 T 编号对应[数据字典](#dictionary)。连线 F 编号对应[外键矩阵](#foreign-keys)。靠近某个框的数值，表示另一端一行可关联该框的行数。

![图 1   全部 24 张表和 32 条外键。绿色为作品目录，蓝色为用户社区，棕色为来源与观测。](diagrams/final/er-all.svg)

图 1   全部 24 张表和 32 条外键。绿色为作品目录，蓝色为用户社区，棕色为来源与观测。

例如 F13 表示每条评分指向一部作品，一部作品可以没有评分或有多条评分。虚线 F01–F03 的条件必选性见[目录分区图](#catalog)。

<a id="catalog"></a>

### 作品目录与品类约束

P 标出主键成员，U 标出唯一约束成员。同一表内相同的 P、U 或 F 编号须合并理解。分区图只列关键字段，完整列集见数据字典。

![图 2   作品、三类详情、创作者和标签。双向引用确保作品品类与详情一致。](diagrams/final/er-catalog.svg)

图 2   作品、三类详情、创作者和标签。双向引用确保作品品类与详情一致。

#### 作品与详情表的双向外键约束

电影详情表（T02）以 `work_id` 为主键，每部电影最多对应一条详情记录。`work_type` 固定为 `movie`，复合外键 F04 要求作品编号和品类同时匹配作品表（T01），从而阻止图书或音乐关联电影详情。

F04 只能保证已有详情指向正确的作品。为保证电影在发布和下架后都有详情，作品状态为 `active` 或 `retired` 时，生成列 `required_movie_id` 取当前作品编号，外键 F01 检查对应详情是否存在。草稿允许暂缺详情。图书和音乐采用相同规则，三个品类的引用互斥。

#### 创作者署名与标签关联

作品署名表（T06）的联合主键包含职务，因此同一人可以在一部作品中兼任导演和编剧。作品标签表（T08）单独记录作品与标签的对应关系，增删标签不影响署名和评分。

<a id="community"></a>

### 用户行为与社区关系

评分、短评和状态标记分别关联用户与作品。用户可以直接发表短评，删除短评后原有评分仍然保留。

![图 3   用户到作品的多条独立路径。F23 是关注发起者，F24 是目标用户。](diagrams/final/er-community.svg)

图 3   用户到作品的多条独立路径。F23 是关注发起者，F24 是目标用户。

#### 豆列归属与用户互动

豆列的 owner_id 指向唯一创建者。成员由豆列号和作品号共同标识，推荐语属于这次收录。点赞由短评号和用户号共同标识，只能指向本站短评。

关注关系具有方向性，互相关注需要两条记录。好友动态根据当前关注关系查询评分和短评，取消关注后，对方的动态随即从列表中移除。

<a id="source"></a>

### 来源条目与观测历史

同一个外部条目可以分多次导入。来源条目表保存外部编号与本站作品的对应关系，观测表按批次记录评分和短评的变化。

![图 4   一次观测由来源条目和批次共同定位。两条复合外键在 T24 共享 record_id。](diagrams/final/er-source.svg)

图 4   一次观测由来源条目和批次共同定位。两条复合外键在 T24 共享 record_id。

#### 条目与短评的观测历史

来源条目表（T19）记录外部条目与本站作品的映射。条目观测表（T21）以条目号和批次号为联合主键，同一批次中每个条目最多记录一次。外部评分快照表（T22）沿用 T21 的联合主键，每次观测最多对应一条评分。表结构允许暂缺评分，当前导入函数会为每次成功的条目观测写入一条评分。

T23 保存条目内的短评标识和可见状态。T24 通过 F31 引用条目观测，通过 F32 引用外部短评。两条外键共用 `record_id`，可避免不同条目下的同名评论键造成错误关联。

外部短评撤回时，系统新增一条正文为 `NULL` 的观测记录。查询时先取每条短评最近一次有效观测，再排除正文为空的记录。某批次未采集到该短评时，仍保留此前的状态。

<a id="relations"></a>

## 2. 关系模式与规范化

<a id="schema"></a>

### 作品与账号的关系模式

下表列出各关系的全部属性、主键（P）和唯一约束（U）。复合键的列顺序与数据库定义一致。字段的可空性与默认值见[数据字典](#dictionary)，外键的引用列和删除规则见[外键矩阵](#foreign-keys)。

| 表号 | 关系名与属性 | 主键及其他唯一约束 |
| --- | --- | --- |
| T01 | works<br>(work_id, work_type, title, original_title, release_value, synopsis, state, required_movie_id, required_book_id, required_music_id) | P  work_id<br>U  work_id, work_type |
| T02 | movie_details<br>(work_id, runtime_min, cut_label, work_type) | P  work_id |
| T03 | book_details<br>(work_id, isbn, publisher, edition, pages, work_type) | P  work_id |
| T04 | music_details<br>(work_id, label_name, medium, work_type) | P  work_id |
| T05 | creators<br>(creator_id, name, kind) | P  creator_id |
| T06 | work_credits<br>(work_id, creator_id, role, position) | P  work_id, creator_id, role |
| T07 | tags<br>(tag_id, tag_key) | P  tag_id<br>U  tag_key |
| T08 | work_tags<br>(work_id, tag_id) | P  work_id, tag_id |
| T09 | users<br>(user_id, username_key, nickname, password_hash, registered_at, enabled) | P  user_id<br>U  username_key |
| T10 | sessions<br>(session_id, user_id, token_digest, issued_at, expires_at, revoked_at) | P  session_id<br>U  token_digest |
| T11 | ratings<br>(rating_id, user_id, work_id, stars, created_at, updated_at) | P  rating_id<br>U  user_id, work_id |
| T12 | reviews<br>(review_id, user_id, work_id, body, created_at, updated_at) | P  review_id<br>U  user_id, work_id |

T01 的 U 包含主键，是复合外键所需的非最小超键。T06 的 position 可空且可重复，不能替代职务成为署名键。

<a id="schema-social"></a>

### 社区与来源的关系模式

复合键的各列共同标识一行。相同的作品号、评论键、用户号允许出现在不同组合中。外部观测的键保留批次维度，避免新数据覆盖历史。

| 表号 | 关系名与属性 | 主键及其他唯一约束 |
| --- | --- | --- |
| T13 | review_likes<br>(review_id, user_id, liked_at) | P  review_id, user_id |
| T14 | user_work_status<br>(user_id, work_id, status, changed_at) | P  user_id, work_id |
| T15 | collections<br>(collection_id, owner_id, name, description, created_at) | P  collection_id |
| T16 | collection_items<br>(collection_id, work_id, reason, added_at) | P  collection_id, work_id |
| T17 | follows<br>(follower_id, followee_id, followed_at) | P  follower_id, followee_id |
| T18 | sources<br>(source_id, source_code, policy_ref, permitted) | P  source_id<br>U  source_code |
| T19 | source_records<br>(record_id, source_id, namespace, external_id, work_id, locator) | P  record_id<br>U  source_id, namespace, external_id |
| T20 | import_batches<br>(batch_id, batch_key, started_at, state) | P  batch_id<br>U  batch_key |
| T21 | record_observations<br>(record_id, batch_id, observed_at, payload_digest) | P  record_id, batch_id |
| T22 | source_rating_snapshots<br>(record_id, batch_id, score, scale_min, scale_max, voter_count) | P  record_id, batch_id |
| T23 | source_reviews<br>(record_id, comment_key, visible) | P  record_id, comment_key |
| T24 | review_observations<br>(record_id, comment_key, batch_id, body) | P  record_id, comment_key, batch_id |

T17 的关注者与被关注者按固定顺序组成主键，交换两列的值表示反向关注。T24 的主键由条目号、评论键和批次号组成，其中条目号和批次号共同引用 T21。

<a id="keys"></a>

### 函数依赖与候选键

候选键必须在所有合法数据中保持唯一。作品名称和创作者姓名均允许重复，即使当前样例中没有重名，也不能将其作为候选键。

#### 评分表的候选键推导

把评分关系记作 R(I, U, W, S, C, M)，分别表示评分号、用户号、作品号、星级、首次发表时间和修改时间。主键和非空唯一约束给出两组决定关系。

```text
I       → U, W, S, C, M
(U, W)  → I, S, C, M
```

I 和 (U, W) 的属性闭包都包含 R 的全部属性。由于用户可以评价多部作品，同一部作品也可以由多人评价，U 和 W 单独都不能确定一条评分。因此，I 和 (U, W) 都是候选键。仅以评分号为主键无法限制重复评分，还需对用户号和作品号设置联合唯一约束。

#### 其他关系的函数依赖

| 关系 | 决定项与边界 |
| --- | --- |
| T02–T04、T05、T15 | 三类作品详情的描述属性由作品编号决定，创作者和豆列的描述属性分别由创作者编号和豆列编号决定。版本标记、ISBN、创作者姓名和豆列名称均允许重复。 |
| T07、T09、T10、T18–T20 | 代理主键与另一组非空 U 都能决定整行。T19 的外部身份由来源、命名空间、外部编号三列共同组成。 |
| T11、T12 | 代理主键和用户作品对均为候选键。评分与短评是独立事实，不能由一者推出另一者。 |
| T06、T08、T13、T14、T16、T17 | 联合主键表示参与关系。T08 只有两个键列。T16 的推荐语取决于完整收录关系。 |
| T21–T24 | 同一条目可以有多次观测。T23 的可见性由条目和评论键决定，T24 的正文还依赖批次。 |

T01 由 work_id 决定所有业务属性。T10 的令牌摘要与会话号同为候选键，用户号不能唯一定位一次登录。

<a id="normal"></a>

### 无损分解与受控冗余

#### 署名与标签的独立存储

设 W 是作品，C 是创作者，R 是职务，G 是标签。如果把它们并成一张表，一部作品的两项署名与三个独立标签需要六行。更改一项署名需修改三处，删除最后一个标签还可能使全部署名消失。

在署名与标签相互独立的业务前提下，W 多值决定 (C, R)，也多值决定 G。单凭 W 无法确定具体署名或标签，因而 W 不构成超键。这两个非平凡多值依赖使原关系违反第四范式，即使该表没有非平凡函数依赖。

将原关系分解为署名 (W, C, R) 和作品标签 (W, G) 后，上例只需保存 2 条署名和 3 条标签关联。两个投影按 W 自然连接即可恢复原关系。由于同一作品的署名与标签相互独立，连接不会产生额外的无效组合，因此该分解是无损的。实际署名表中，(W, C, R) 还决定可选的署名位次。

#### 范式判断与适用条件

| 层次 | 判断依据与实际处理 |
| --- | --- |
| 第一范式 | 单元格只表达一个业务值。标签、署名、短评逐行存储。JSONB 用于函数输入，数组和聚合 JSON 用于视图输出。 |
| 第二范式 | 非主属性依赖完整候选键。例如豆列名称由豆列号决定，保留在 T15。只有成员推荐语和加入时间留在 T16。 |
| 第三范式与 BCNF | 导演姓名随创作者号存于 T05，标签文本随标签号存于 T07。按前文列明的业务依赖，去掉实现辅助列后，每个非平凡决定项都是超键。 |
| 第四范式的范围 | 上述分解消除已知的独立多值重复。如果业务变成“某个标签只描述某项署名”，则必须保留那项关联，不能再自由组合。 |

#### 物理实现保留的冗余

三类详情的 work_type 由 CHECK 锁定，空集就能决定这个非主属性。因此严格按物理列分析，这三表有第三范式与 BCNF 的例外。保留此列可用复合外键拒绝类型错配。T01 的三个反向引用由数据库生成，应用不能独立改写，可以在事务结束时检查详情是否齐全。

<a id="integrity"></a>

## 3. 完整性约束与事务控制

<a id="constraints"></a>

### 约束与状态迁移

字段取值由 `CHECK` 限制，主键和唯一约束防止重复记录，外键保证引用完整性。涉及修改前的值、短评作者或其他表状态的规则，由触发器和受控函数检查。

#### 作品发布条件

插入作品只能从 draft 开始。允许 draft → active、active → retired、retired → active，也允许状态不变。作品号和品类不可修改。下架保留原有身份与相应详情，公开目录只读取 active。

发布电影时，在同一事务中依次创建草稿、写入电影详情并更新发布状态。若电影详情引用了图书或音乐的作品编号，复合外键 F04 会立即拒绝该记录，返回 `23503`。外键 F01 默认在事务结束时检查已发布的电影是否有对应详情，缺少详情时同样返回 `23503`。也可执行 `SET CONSTRAINTS ALL IMMEDIATE` 提前检查。若在电影详情表中显式将 `work_type` 设为 `book` 或 `music`，则违反该表的 `CHECK` 约束，返回 `23514`。

#### 行级触发器及其职责

| 触发器或绑定范围 | 事件与验证内容 |
| --- | --- |
| tr_work_state<br>tr_batch_state<br>tr_mapping_fixed | lifecycle 控制作品与批次的插入、更新。来源映射在更新或删除前直接拒绝，避免历史观测指向另一部作品。 |
| tr_ratings_edit<br>tr_reviews_edit | keep_authorship 在更新前只放行星级或正文，数据库重算修改时间并确保不倒退。用户、作品号及发表时间保持不变。 |
| tr_review_likes_guard | 插入和更新前核对目标短评及作者，禁止自赞。不允许通过 UPDATE 把赞转给其他人或其他短评。 |
| tr_sessions_guard<br>tr_users_disable | 新会话必须属于已启用账号。已有会话只能被撤销，撤销时间不能反改。启用变为停用后撤销全部未撤销会话。 |
| tr_in_ 系列 5 个 | 来源条目和外评身份在插入前核对来源。条目观测、评分快照、外评观测还须属于待处理批次，已有观测禁止更新和删除。 |

实库 64 个 CHECK、24 个主键、9 个 UNIQUE 和 32 个外键共 129 项。92 个 NOT NULL 列另计，生成列与默认值不重复计入约束总数。

<a id="foreign-keys"></a>

### 外键矩阵（作品、账号与互动）

左列为持有外键的引用表，右列为被引用表。复合键按所列顺序逐列匹配。删除动作指删除右侧的父行时如何处理左侧的引用。所有外键的 ON UPDATE 均为 NO ACTION。

| 编号 | 引用表与外键列 | 被引用表与目标列 | 删除动作 |
| --- | --- | --- | --- |
| F01 | T01  required_movie_id | T02  work_id | NO ACTION |
| F02 | T01  required_book_id | T03  work_id | NO ACTION |
| F03 | T01  required_music_id | T04  work_id | NO ACTION |
| F04 | T02  work_id, work_type | T01  work_id, work_type | CASCADE |
| F05 | T03  work_id, work_type | T01  work_id, work_type | CASCADE |
| F06 | T04  work_id, work_type | T01  work_id, work_type | CASCADE |
| F07 | T06  work_id | T01  work_id | CASCADE |
| F08 | T06  creator_id | T05  creator_id | RESTRICT |
| F09 | T08  work_id | T01  work_id | CASCADE |
| F10 | T08  tag_id | T07  tag_id | RESTRICT |
| F11 | T10  user_id | T09  user_id | CASCADE |
| F12 | T11  user_id | T09  user_id | RESTRICT |
| F13 | T11  work_id | T01  work_id | RESTRICT |
| F14 | T12  user_id | T09  user_id | RESTRICT |
| F15 | T12  work_id | T01  work_id | RESTRICT |
| F16 | T13  review_id | T12  review_id | CASCADE |

#### 延迟检查与级联删除

F01–F03 为 DEFERRABLE INITIALLY DEFERRED，允许事务内暂缺详情，最终检查时必须补齐。其余 29 条均不可延迟。CASCADE 用于依附于父行的详情、署名、作品标签、会话和点赞等记录。

删除本站短评时，F16 会级联删除对应的点赞记录。评分表（T11）不引用短评表，因此该用户对作品的评分不受影响。

<a id="foreign-source"></a>

### 外键矩阵（社区与外部观测）

[F16](#foreign-keys) 和 F17 分别将点赞记录关联到本站短评和点赞用户。F23 与 F24 均引用用户表，分别标识关注者和被关注者。F29 和 F31 引用同一批次的条目观测，F32 进一步校验外部短评是否属于该条目。

| 编号 | 引用表与外键列 | 被引用表与目标列 | 删除动作 |
| --- | --- | --- | --- |
| F17 | T13  user_id | T09  user_id | RESTRICT |
| F18 | T14  user_id | T09  user_id | RESTRICT |
| F19 | T14  work_id | T01  work_id | RESTRICT |
| F20 | T15  owner_id | T09  user_id | RESTRICT |
| F21 | T16  collection_id | T15  collection_id | CASCADE |
| F22 | T16  work_id | T01  work_id | RESTRICT |
| F23 | T17  follower_id | T09  user_id | RESTRICT |
| F24 | T17  followee_id | T09  user_id | RESTRICT |
| F25 | T19  source_id | T18  source_id | RESTRICT |
| F26 | T19  work_id | T01  work_id | RESTRICT |
| F27 | T21  record_id | T19  record_id | RESTRICT |
| F28 | T21  batch_id | T20  batch_id | RESTRICT |
| F29 | T22  record_id, batch_id | T21  record_id, batch_id | RESTRICT |
| F30 | T23  record_id | T19  record_id | RESTRICT |
| F31 | T24  record_id, batch_id | T21  record_id, batch_id | RESTRICT |
| F32 | T24  record_id, comment_key | T23  record_id, comment_key | RESTRICT |

#### 外键对删除操作的限制

共 8 条 CASCADE、21 条 RESTRICT 和 3 条 NO ACTION。删除豆列时，F21 级联删除成员，作品行不受影响。F22 则阻止删除仍被豆列收录的作品。仍有来源映射、评分或关注关系时，父行同样受到相应的 RESTRICT 保护。

外键动作说明结构上的引用规则。应用能否发起删除还取决于它被授予的函数、函数内的所有权检查和触发器。作品下架、用户停用和外评隐藏均通过状态表达。

<a id="import"></a>

### 清洗样例与幂等导入

导入程序按来源、命名空间和外部编号识别条目，再按批次核对同一条目的观测内容。

#### 《肖申克的救赎》的数据映射

导入《肖申克的救赎》时，程序按来源、电影命名空间和外部编号定位作品，将发行日期、片长、导演署名和标签分别写入对应的表。豆瓣评分和评价人数存入外部评分快照表（T22）。在本站用户首次评分前，评分表（T11）中该片的记录数为零。

榜单 DOM 取得 10 个条目，1 部详情来自手动保存的 HTML，另 9 部来自选定的已打开页面。清洗文件保留多上映日期及来源，作品表只保存选定的发行值。8 条详情直接提供 2–10 量表，另 2 条只沿用同来源一致的量表边界，分数与人数取各条实际记录。

#### 同一事务内的处理顺序

| 环节 | 判定和动作 |
| --- | --- |
| 锁定来源与批次 | import_work 要求 READ COMMITTED。先锁定已准入来源，再按 batch_key 创建或取得批次并加行锁，减少两个导入者重复创建作品的机会。 |
| 解析身份 | 用 (source_id, namespace, external_id) 查 T19。新身份经 new_draft 建草稿、相应详情、署名和标签。已知身份沿用原 work_id。 |
| 核对重放 | 同条目同批次时比较 observed_at 与 JSONB 文本转换为 UTF-8 后的 SHA-256 摘要。两者均相同返回原号，冲突报 23505。 |
| 追加与发布 | 新观测只能进入 pending。接受或失败后批次关闭。管理角色验收、发布并设置外评可见性。本次 1 + 9 两组在一个事务内提交。 |

#### 入库验收

10 部电影中有两部由同一位导演执导，核实后共用同一条创作者记录。因此，10 条署名对应 9 位导演。另有 16 个标签、32 条标签关联、10 项外部评分和 20 条外部短评。重复导入相同数据未产生新记录。将最后一部电影的外部评分改为 11 后，数据库返回 `23514`，同一事务中的两组数据均已回滚。

<a id="roles"></a>

### 角色权限与读取边界

网站通过公开视图查询作品，通过受控函数处理会话和用户操作。导入角色负责核对批次，管理角色负责作品发布。数据库分别授予对象所有权、函数执行权限和业务访问权限。

#### 六个核心非登录角色

| 角色 | 权限范围 |
| --- | --- |
| pj2_owner | 拥有基础表、视图及两项内部函数。应用不使用对象所有者身份。 |
| pj2_guard | 持有 24 个 SECURITY DEFINER 函数。代码限定对象模式名，固定 search_path 为 pg_catalog、pg_temp。内部辅助函数不向应用开放。 |
| pj2_app | 查询 8 个公开视图。可执行 12 个入口，覆盖个人信息、记录、网络、动态、互动、状态、豆列、关注和本人点赞。不能直接读写评分表。 |
| pj2_auth_writer | 仅通过 register_account、login_lookup、issue_session 和 logout 注册、查验登录信息、签发和撤销会话。 |
| pj2_ingest | 执行 import_work 并读取 v_import_receipts。按身份、摘要及关系核对导入结果，回执不含短评正文。 |
| pj2_admin | 读取回执，执行 visibility。按列管理来源许可、批次和作品状态、账号启用及外评显示。不授予读取口令或会话摘要的权限。 |

#### 公开视图的查询范围

v_catalog 汇总作品、标签、署名和短评数。v_work_tags 展开作品与标签的配对。v_stats 提供本站评分人数。v_reference 和 v_external_reviews 分别提供可用的外部评分和短评。

v_reviews 按短评号统计点赞，停用作者隐去用户号，昵称显示“已停用用户”。v_people 仅显示已启用者。v_collections 保留已启用用户的空豆列，只展开仍在架的成员。9 个视图均设置 security_barrier。

本地启动器为应用和认证准备两条独立连接。每个事务检查当前角色、会话身份及目标库。受信任的启动器管理连接身份。原初始化入口另有 pj2_migrate 迁移角色，不参与网站请求，隔离复现只建六个核心角色。

<a id="transactions"></a>

### 并发写入与一致读取

#### 并发写入中的唯一性约束

两个事务同时为同一条短评点赞时，页面预检查可能都显示尚未点赞。数据库通过联合主键 `(review_id, user_id)` 处理同一用户的重复请求。后写入的事务等待先写入的事务结束。先写入的事务提交后，重复插入返回 `23505`。若先写入的事务回滚，等待中的事务可以继续插入。

| 双连接实测 | 竞争的键 | 等待次数 | 提交 / 冲突 | 最终行数 |
| --- | --- | --- | --- | --- |
| 豆列加片 | 豆列号、作品号 | 1 | 1 / 1 | 1 |
| 短评点赞 | 短评号、用户号 | 1 | 1 / 1 | 1 |
| 关注用户 | 发起人、目标用户 | 1 | 1 / 1 | 1 |

社区并发测试使用两个独立的 PostgreSQL 写入连接，共观察到 3 次等待。另一次测试通过 HTTP 并发提交重复评分，两个请求分别返回 303 和 409。该测试复用应用连接，验证的是请求处理和数据库错误到 HTTP 状态码的映射。

#### 锁定对象与操作主体

常规写入采用 READ COMMITTED。actor 通过摘要识别用户，锁定账号和有效会话。退出先用 FOR UPDATE 锁住账号再撤销会话。停用账号要求同一隔离级别，以免漏掉刚签发的会话。

评分前锁定在架作品，改删限定当前用户与作品。更改成员先锁定本人豆列。点赞对短评取 FOR KEY SHARE，避免与删除冲突。改分未设版本号，同一用户的后续合法修改可覆盖前值。

```sql
UPDATE pj2.ratings SET stars=val::numeric WHERE user_id=u AND work_id=w;
```

上述 SQL 取自 `interact` 的评分修改逻辑。用户编号 `u` 由已验证的会话提供，调用者无法指定其他用户。当前用户没有对应评分时，函数返回 `42501`。

#### 页面查询的快照一致性

多查询页面采用 REPEATABLE READ，避免在分页总数与明细之间读入新提交的记录。游客查询可设 READ ONLY。登录态需通过 FOR SHARE 校验会话，因而不把该事务设成只读。

测试中，引用不存在的记录时，数据库返回 `23503`。用户给自己的短评点赞或关注自己时，数据库返回 `23514`。应用角色直接读取评分表时，数据库返回 `42501`。事务回滚测试先写入作品标记和评分，再提交非法分值。事务回滚后，两项记录均未保留。序列已分配的编号可能出现空缺。

<a id="statistics"></a>

## 4. 本站评分与外部评分

<a id="votes"></a>

### 本站评分的统计口径

评分表只保存每位用户对每部作品的当前评分。首次评分时插入记录，修改时更新原记录，撤销时删除记录。视图 `v_stats` 实时计算平均分、评分人数和各星级人数，作品表不重复保存这些统计值。

#### 按作品聚合后再连接

```sql
SELECT w.work_id,w.title,w.work_type,w.release_value,
       a.mean_score,coalesce(a.votes,0) AS votes,
       coalesce(a.s1,0) AS s1,coalesce(a.s2,0) AS s2,coalesce(a.s3,0) AS s3,
       coalesce(a.s4,0) AS s4,coalesce(a.s5,0) AS s5
FROM pj2.works w LEFT JOIN (
 SELECT work_id,avg(stars) AS mean_score,count(*) AS votes,
        count(*) FILTER (WHERE stars=1) AS s1,count(*) FILTER (WHERE stars=2) AS s2,
        count(*) FILTER (WHERE stars=3) AS s3,count(*) FILTER (WHERE stars=4) AS s4,
        count(*) FILTER (WHERE stars=5) AS s5
 FROM pj2.ratings GROUP BY work_id
) a USING(work_id) WHERE w.state='active';
```

以上 SQL 摘自 [04_statistics.sql](../database/init/04_statistics.sql) 中的 `v_stats` 视图定义。每部在架作品对应一行，`s1` 至 `s5` 分别表示各星级的评分人数。

#### 暂无评分时的处理与榜单排序

评分表对用户编号和作品编号设置联合唯一约束，且星级不能为空。因此，按作品分组后的记录数就是评分人数，也等于五个星级的人数之和。平均分为各星级按人数加权求和后除以评分人数。对于暂无评分的作品，左连接保留作品信息，评分人数和各星级人数均为 0，平均分为 `NULL`，页面显示“暂无本站评分”。

高分榜仅收录已有本站评分的电影，依次按平均分（`mean_score`）降序、评分人数（`votes`）降序和作品编号（`work_id`）升序排列。排序使用数据库返回的均分原值。账号停用后，已发表的评分仍参与统计。作品下架后不再出现在该视图中。

#### 外部初始评分单列展示

v_reference 只选来源允许、作品在架、批次已接受的快照。每个来源条目按观测时间和批次号降序取首条。电影页再按指定来源和命名空间选择，观测时间相同时优先较大条目号。外部评分、量表与人数单列，始终不参与本站均分。

<a id="aggregation"></a>

### 多表连接对评分统计的影响

#### 重复计数与均分偏差

同一部作品有 3 条评分（5、5、2 星）、2 个标签和 2 条短评。直接连接这三组明细后，每条评分出现 2 × 2 次，统计结果由 3 条、合计 12 星变为 12 条、合计 48 星。

| 处理方法 | 计数 | 星数合计 | 平均分 | 判断 |
| --- | --- | --- | --- | --- |
| 先按作品聚合 | 3 | 12 | 4 | 与原始评分记录一致 |
| 直接连接后聚合 | 12 | 48 | 4 | 每条评分均出现四次，均分不变，人数为实际人数的四倍 |
| 按分值 DISTINCT | 2 | 7 | 3.5 | 两位用户的五星被合并 |

每条评分重复的次数相同时，分子和分母同时扩大相同倍数，平均分保持不变。若另一部作品仅有一条 1 星评分且只出现一次，两部作品合并后的平均分会被误算为 49/13，实际应为 13/4。同一部作品也可能出现偏差。例如，5 星和 1 星评分分别匹配 3 行和 1 行时，平均分会从 3 变为 4。对于暂无评分的作品，直接在左连接后使用 `COUNT(*)` 还会把保留的作品行计为 1 条评分。

目录视图先从 `v_stats` 取得每部作品的评分统计，再关联已分别汇总的署名、标签和短评数。点赞数由短评视图按短评编号单独统计，增删标签、点赞和外部短评均不影响本站评分。

#### 评分增删改的六次实测

| 步骤 | 人数 | 均分 | 一星 | 二星 | 三星 | 四星 | 五星 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 甲打 5 星 | 1 | 5 | 0 | 0 | 0 | 0 | 1 |
| 乙打 1 星 | 2 | 3 | 1 | 0 | 0 | 0 | 1 |
| 丙丁戊打 2、3、4 星 | 5 | 3 | 1 | 1 | 1 | 1 | 1 |
| 甲改为 2 星 | 5 | 2.4 | 1 | 2 | 1 | 1 | 0 |
| 甲撤销 | 4 | 2.5 | 1 | 1 | 1 | 1 | 0 |
| 其他人也撤销 | 0 | NULL | 0 | 0 | 0 | 0 | 0 |

测试 T6 对同一部电影依次执行评分、修改和撤销操作。六次核对中，评分表、统计视图和页面显示均与上表一致。第五步的星级总和为 10，4 人的平均分为 2.5。外部评分在整个测试中保持不变。

#### 评分变更后统计结果的可见性

| 动作 | 实时均分 | 刷新前快照 | 增量均分 | 全量刷新（ms） |
| --- | --- | --- | --- | --- |
| 首次打 5 星 | 5 | NULL | 5 | 106.971 |
| 改为 2 星 | 2 | 5 | 2 | 115.748 |
| 撤销 | NULL | 2 | NULL | 107.271 |

同一事务内，实时视图和增量统计表均能反映刚写入的评分，物化快照则需要刷新。表中刷新时间取客户端计时的中位数。增量统计仅按预设的操作顺序手工维护，尚未验证并发更新的正确性。网站采用实时视图，不额外保存评分人数或均分。

#### 本站评分人数与均分的一致性校验

```sql
SELECT work_id FROM pj2.v_stats
WHERE votes <> s1 + s2 + s3 + s4 + s5
   OR mean_score IS DISTINCT FROM
      (s1 + 2*s2 + 3*s3 + 4*s4 + 5*s5)::numeric / NULLIF(votes, 0);
```

查询结果为空，表示评分人数、均分和星级分布相互一致。如果所有评分被等倍重复，这项检查仍可能通过。因此，实验还用 Python 逐条汇总原始评分，独立核对各作品的统计结果。九组实验共比对 33,300 项作品统计结果，涵盖未评分作品和各星级人数。

<a id="indexes"></a>

## 5. 索引设计与查询性能

<a id="index-list"></a>

### 查询条件与索引列序

实库有 46 个 B-tree 索引。24 个主键与 9 个唯一约束已覆盖用户名、标签名、用户作品对及点赞关系。下表列出其余 13 个索引。未标 DESC 的键为升序。

| 表号 | 索引名 | 键列、附带列及条件 | 主要用途 |
| --- | --- | --- | --- |
| T01 | ix_works_type_page | work_type, work_id<br>WHERE state='active' | 在架目录按品类分页 |
| T01 | ix_works_title | title<br>WHERE state='active' | 在架片名精确匹配 |
| T08 | ix_work_tags_tag_reverse | tag_id, work_id | 由标签反查作品 |
| T10 | ix_sessions_active_user | user_id<br>WHERE revoked_at IS NULL | 按账号撤销会话 |
| T11 | ix_ratings_work_votes | work_id<br>INCLUDE (stars) | 点查星级和分桶 |
| T11 | ix_ratings_author_feed | user_id, created_at DESC, rating_id DESC | 按作者取近期评分 |
| T12 | ix_reviews_author_feed | user_id, created_at DESC, review_id DESC | 按作者取近期短评 |
| T12 | ix_reviews_work_page | work_id, created_at DESC, review_id DESC | 作品短评稳定翻页 |
| T15 | ix_collections_owner_page | owner_id, created_at DESC, collection_id DESC | 列出用户的豆列 |
| T17 | ix_follows_fans | followee_id, followed_at DESC, follower_id | 反查用户的粉丝 |
| T19 | ix_source_records_work_sources | work_id, record_id | 找到作品对应的来源 |
| T21 | ix_record_observations_latest | record_id, observed_at DESC, batch_id DESC | 取同一条目最近观测 |
| T24 | ix_review_observations_batch_link | record_id, batch_id | 按条目与批次连外评 |

#### 标签与关注关系的反向索引

作品标签表的主键以 `work_id` 开头，适合查询一部作品的全部标签。按标签筛选作品则使用以 `tag_id` 开头的反向索引。同理，关注表的主键用于查询关注列表，反向索引用于查询粉丝列表。

INCLUDE 中的 stars 只供读取。会话索引排除已撤销行，查询仍须检查到期时间。外键不会自动在引用列上建立索引，低频反查可保留扫描。

<a id="plans"></a>

### 查询执行计划与性能分析

原实验使用 100、1,000 和 10,000 部合成作品。基线保留 33 个约束索引。单列组增加 6 个索引，项目组增加当时的 12 个索引。图 5 及后文写入实验均未计入新片名索引。各组预热 1 轮，正式执行 11 轮。

![图 5   万部规模的执行时间中位数，单位为毫秒。各小图独立从零起算，只在同一小图内比较条长。](diagrams/final/plan-time.svg)

图 5   万部规模的执行时间中位数，单位为毫秒。各小图独立从零起算，只在同一小图内比较条长。

样本含 121,946 条评分、31,988 条短评和 27,005 个标签关联。EXPLAIN 记录 ANALYZE、BUFFERS、WAL 和 JSON 计划。共 2,376 份计划，根节点共享读入块均为零，结果反映热缓存条件。

#### 扫描、排序与连接策略

规模从百部增至万部时，评分点查的基线由 0.318 增至 11.547 ms，项目组由 0.056 变为 0.057 ms。万部基线顺序扫描过滤 121,934 行，项目组以 Index Only Scan 命中 12 条评分，回表 0 次，根节点命中块中位数由 1,140 降至 4。单列组也只需 0.062 ms，主要收益来自以作品号定位。持续写入后回表情况可能改变。

热门作品的 2,000 条短评在单列组中先取出再排序。项目组按作品号、发表时间和短评号有序读取，取得 5 行即停。稀有标签命中 10 部，采用 Nested Loop。热门标签命中 6,000 部，转为 Merge Join。

#### 按片名精确定位与按关键词搜索

原实验中，片名等值查询加索引后从 2.290 降到 0.039 ms。现用非唯一部分索引查在架作品，首页按片名和年份选出作品号，再取详情。电影库保留 ILIKE 包含搜索，两端带通配符时三组都采用顺序扫描。

<a id="cost"></a>

### 索引成本与应用查询复测

#### 索引的存储与写入开销

| 万部规模的指标 | 仅约束 | 单列组 | 原项目组 |
| --- | --- | --- | --- |
| 索引数量 | 33 | 39 | 45 |
| 索引空间（MiB） | 11.66 | 15.09 | 25.02 |
| 新增 100 条评分（ms） | 1.366 | 2.359 | 2.082 |
| 修改 100 条评分（ms） | 3.306 | 4.144 | 3.856 |
| 插入 WAL（字节） | 24,858 | 37,960 | 40,642 |
| 改分 WAL（字节） | 31,202 | 44,168 | 47,796 |

项目组的索引比基线多占约 13.36 MiB。修改星级时还需更新覆盖索引，写前日志量随之增加。全量统计需要处理所有评分，项目组先汇总 9,999 部已有评分的作品，再通过左连接保留 1 部暂无评分的作品，共耗时 153.187 ms。单部作品查询的性能提升不能直接推算到全量统计。

#### 片名与标签的应用查询复测

在万部合成电影上以 pj2_app 执行 11 轮。首页精确匹配的中位耗时从 60.965 降至 0.265 ms。双标签查询使用反向索引，先按作品号取交集再分页。计数和当页明细的合计中位耗时从 234.580 降至 9.868 ms。七组查询返回的总数、页内顺序及各字段一致。计时只包含数据库执行，不含网络传输和页面渲染。 参见[各组参数、执行计划与复现命令](experiments/README.md#catalog-search)。

<a id="dictionary"></a>

## 6. 数据字典

### 字段标记说明

“非空”标明数据库是否禁止 NULL。非空字段可由应用赋值，也可使用默认值或由数据库生成。P、U 分别标识主键和唯一约束，F 编号定位[外键矩阵](#foreign-keys)中的引用。每张表内相同标识须合并读取。破折号表示无对应键或未声明默认值。

“自增”为 GENERATED ALWAYS AS IDENTITY。“生成”为存储生成列。“语句时刻”为 statement_timestamp()。timestamptz 为带时区时间戳，有限值排除正负无穷。

长度按字符计。标有“字”的文本须含至少一个非空白字符。标有 btrim 的值还须与 btrim(值) 相同，即首尾无普通空格。职务和用户名的特殊规则见各自表下方。可空列有值时也受限制。

| 作品与分类 | 账号与社区 | 关注与外部数据 |
| --- | --- | --- |
| [T01 作品](#t01) | [T09 用户](#t09) | [T17 用户关注](#t17) |
| [T02 电影详情](#t02) | [T10 登录会话](#t10) | [T18 数据来源](#t18) |
| [T03 图书详情](#t03) | [T11 评分](#t11) | [T19 来源条目](#t19) |
| [T04 音乐详情](#t04) | [T12 短评](#t12) | [T20 导入批次](#t20) |
| [T05 创作者](#t05) | [T13 短评点赞](#t13) | [T21 条目观测](#t21) |
| [T06 作品署名](#t06) | [T14 用户标记](#t14) | [T22 外部评分快照](#t22) |
| [T07 标签](#t07) | [T15 豆列](#t15) | [T23 外部短评](#t23) |
| [T08 作品标签](#t08) | [T16 豆列成员](#t16) | [T24 外部短评观测](#t24) |

### 作品主表

<a id="t01"></a>

#### T01 作品 · `works`

每行对应一个可以独立评分的发行版本。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P U | 自增 | 可单独评分的发行条目标识 |
| work_type | text | 是 | U | — | 品类，movie、book、music |
| title | text | 是 | — | — | 作品主标题，1–320 字 |
| original_title | text | 否 | — | — | 原名，1–320 字 |
| release_value | text | 是 | — | — | 发行值，年、年月或有效年月日 |
| synopsis | text | 是 | — | — | 内容简介，1–20,000 字 |
| state | text | 是 | — | draft | 发布状态，draft、active、retired |
| required_movie_id | bigint | 否 | F01 | 生成 | 电影详情的条件引用 |
| required_book_id | bigint | 否 | F02 | 生成 | 图书详情的条件引用 |
| required_music_id | bigint | 否 | F03 | 生成 | 音乐详情的条件引用 |

#### 发行精度与条件列

发行值允许 YYYY、YYYY-MM 和 YYYY-MM-DD，年份为 1000 至 9999。月份须有效，完整日期再交给 make_date 验证。只知道年份时保留年份，不补造 1 月 1 日。

每个 required 列只在本品类且状态为 active 或 retired 时取 work_id，其他情况下为 NULL。三列中至多一列有值。

### 三种作品详情

<a id="t02"></a>

#### T02 电影详情 · `movie_details`

每行补充一部电影的专属属性。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F04 | — | 沿用作品号，每部电影至多一行 |
| runtime_min | integer | 否 | — | — | 片长，以分钟计，正整数 |
| cut_label | text | 否 | — | — | 剪辑版本说明，1–240 字 |
| work_type | text | 是 | F04 | movie | 品类标记，仅 movie |

<a id="t03"></a>

#### T03 图书详情 · `book_details`

每行补充一种图书版本的专属属性。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F05 | — | 沿用作品号，每本书至多一行 |
| isbn | text | 否 | — | — | 书号原文，1–240 字 |
| publisher | text | 否 | — | — | 出版社，1–240 字 |
| edition | text | 否 | — | — | 版次，1–240 字 |
| pages | integer | 否 | — | — | 页数，正整数 |
| work_type | text | 是 | F05 | book | 品类标记，仅 book |

<a id="t04"></a>

#### T04 音乐详情 · `music_details`

每行补充一项音乐发行的专属属性。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F06 | — | 沿用作品号，每项音乐至多一行 |
| label_name | text | 否 | — | — | 厂牌，1–240 字 |
| medium | text | 否 | — | — | 发行介质，1–240 字 |
| work_type | text | 是 | F06 | music | 品类标记，仅 music |

三类详情表均以作品编号为主键。`work_type` 的默认值和固定值约束共同保证品类正确。片长、页数或介质未知时可留空，其中片长和页数必须为正整数，不能用 0 表示未知。

ISBN 按来源原文保存，仅限制长度及非空白。现有模型不假定每个版本都有规范书号，也未设置书号唯一约束。

### 创作者、职务与标签

<a id="t05"></a>

#### T05 创作者 · `creators`

每行是一个可被多部作品引用的署名主体。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| creator_id | bigint | 是 | P | 自增 | 创作者标识，允许同名 |
| name | text | 是 | — | — | 署名主体名称，1–160 字 |
| kind | text | 是 | — | — | 主体类别，person、group |

<a id="t06"></a>

#### T06 作品署名 · `work_credits`

每行记录一位创作者在一部作品中的一项职务。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F07 | — | 署名所属作品 |
| creator_id | bigint | 是 | P F08 | — | 参与署名的个人或团体 |
| role | text | 是 | P | — | 单一职务，1–48，详见下文 |
| position | integer | 否 | — | — | 展示顺序，正整数，可并列 |

<a id="t07"></a>

#### T07 标签 · `tags`

每行是一项可复用的规范标签。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| tag_id | bigint | 是 | P | 自增 | 标签标识 |
| tag_key | text | 是 | U | — | 规范标签，1–80 字，btrim |

<a id="t08"></a>

#### T08 作品标签 · `work_tags`

每行将一个标签赋予一部作品。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F09 | — | 被归类的作品 |
| tag_id | bigint | 是 | P F10 | — | 附加的一个标签 |

职务列限制为 1 至 48 个字符，首尾不能有普通空格，内容不能含英文逗号、中文逗号或顿号。兼任导演与编剧需要两行。该检查仍允许部分其他空白字符。

署名按职务、位次、创作者号排序，空位次靠后。标签按文本和标签号排序，联合主键防止重复关联。

### 账号与持久化会话

<a id="t09"></a>

#### T09 用户 · `users`

每行对应一个本站账号。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| user_id | bigint | 是 | P | 自增 | 本站用户标识 |
| username_key | text | 是 | U | — | 规范登录名，1–64，详见下文 |
| nickname | text | 是 | — | — | 公开昵称，1–80 字，可重名 |
| password_hash | text | 是 | — | — | 口令哈希，1–512 字，限前缀 |
| registered_at | timestamptz | 是 | — | 语句时刻 | 注册时刻，有限 |
| enabled | boolean | 是 | — | true | 账号是否启用 |

<a id="t10"></a>

#### T10 登录会话 · `sessions`

每行记录一次登录及其有效期。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| session_id | bigint | 是 | P | 自增 | 单次登录的会话标识 |
| user_id | bigint | 是 | F11 | — | 会话所属账号 |
| token_digest | bytea | 是 | U | — | 令牌摘要，恰好 32 字节 |
| issued_at | timestamptz | 是 | — | 语句时刻 | 签发时刻，有限 |
| expires_at | timestamptz | 是 | — | — | 到期时刻，有限且晚于签发 |
| revoked_at | timestamptz | 否 | — | — | 撤销时刻，有限且不早于签发 |

#### 用户名、口令与会话令牌

应用先对登录名做 NFKC 规范化与大小写折叠，再做一次 NFKC 和首尾去空白。数据库禁止空白字符和控制字符，并对结果判重。昵称可重复，公开页面用用户号区分同名者。

应用使用 Argon2id 生成和校验口令哈希。数据库仅检查哈希长度和 `$argon2id$` 前缀。会话表只存储令牌的 SHA-256 摘要，令牌有效期为 8 小时。验证会话时还需确认会话未撤销、未过期且账号处于启用状态。

### 评分与本站短评

<a id="t11"></a>

#### T11 评分 · `ratings`

每行记录一位用户对一部作品的当前评分。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| rating_id | bigint | 是 | P | 自增 | 当前评分记录标识 |
| user_id | bigint | 是 | U F12 | — | 评分用户 |
| work_id | bigint | 是 | U F13 | — | 被评分作品 |
| stars | numeric | 是 | — | — | 星级，1 至 5 的整数 |
| created_at | timestamptz | 是 | — | 语句时刻 | 首次发表时刻，有限 |
| updated_at | timestamptz | 是 | — | 语句时刻 | 最近修改，有限且不早于发表 |

<a id="t12"></a>

#### T12 短评 · `reviews`

每行是一个用户对一部作品当前保留的一条短评。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| review_id | bigint | 是 | P | 自增 | 短评标识，也是点赞目标 |
| user_id | bigint | 是 | U F14 | — | 发表短评的用户 |
| work_id | bigint | 是 | U F15 | — | 被评论作品 |
| body | text | 是 | — | — | 本站短评正文，1–4,000 字 |
| created_at | timestamptz | 是 | — | 语句时刻 | 首次发表时刻，有限 |
| updated_at | timestamptz | 是 | — | 语句时刻 | 最近修改，有限且不早于发表 |

#### 重复提交与评分修改

星级字段使用 `numeric` 类型，取值须满足 `stars BETWEEN 1 AND 5` 和 `stars = trunc(stars)`。这样可以直接拒绝 2.5 等小数，避免先转换为整数时发生舍入。评分函数还要求输入为单个 1 至 5 的数字字符。

评分表和短评表分别对用户编号与作品编号设置联合唯一约束。用户可以只写短评，也可以只评分。对同一作品重复新增评分或短评会触发唯一约束。修改时更新原记录，保留首次发表时间，已有点赞仍关联原短评编号。

### 短评点赞与作品标记

<a id="t13"></a>

#### T13 短评点赞 · `review_likes`

每行是一个用户给一条本站短评的一次有效点赞。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| review_id | bigint | 是 | P F16 | — | 获赞的本站短评 |
| user_id | bigint | 是 | P F17 | — | 点赞人，触发器排除作者 |
| liked_at | timestamptz | 是 | — | 语句时刻 | 点赞时刻，有限 |

<a id="t14"></a>

#### T14 用户标记 · `user_work_status`

每行是一个用户对一部作品的当前标记。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| user_id | bigint | 是 | P F18 | — | 标记人 |
| work_id | bigint | 是 | P F19 | — | 被标记作品 |
| status | text | 是 | — | — | 当前状态，want、doing、done |
| changed_at | timestamptz | 是 | — | 语句时刻 | 最近状态变化时刻，有限 |

want、doing、done 在电影页对应想看、在看、看过。set_status 按用户号与作品号插入或更新，传入空状态时删除原标记。评分、短评的存在与标记无关。

### 豆列和收录关系

<a id="t15"></a>

#### T15 豆列 · `collections`

每行保存一个用户创建的豆列。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| collection_id | bigint | 是 | P | 自增 | 豆列标识 |
| owner_id | bigint | 是 | F20 | — | 创建者，也是管理者 |
| name | text | 是 | — | — | 豆列名称，1–160 字 |
| description | text | 是 | — | — | 豆列简介，1–2,000 字 |
| created_at | timestamptz | 是 | — | 语句时刻 | 创建时刻，有限 |

<a id="t16"></a>

#### T16 豆列成员 · `collection_items`

每行是豆列与作品的一次收录关系。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| collection_id | bigint | 是 | P F21 | — | 所属豆列 |
| work_id | bigint | 是 | P F22 | — | 被收录的作品 |
| reason | text | 否 | — | — | 可选推荐语，1–1,000 字 |
| added_at | timestamptz | 是 | — | 语句时刻 | 加入时刻，有限 |

#### 推荐语与豆列成员的关系

同一部电影在不同豆列中的推荐理由可能不同，因此推荐语保存在豆列成员表中，由 `(collection_id, work_id)` 共同确定。豆列创建者由豆列编号确定，成员表无需重复保存。

豆列可以重名，也可以为空。[视图 `v_collections`](../database/init/05_public.sql) 通过左连接保留没有在架作品的豆列。[应用层查询](../app/community.py) 使用 `COUNT(c.work_id)` 统计每个豆列的可见作品数。没有在架作品时，左连接保留的行中 `c.work_id` 为 `NULL`，因此计数为 0。若使用 `COUNT(*)`，该行也会被计入，结果为 1。

#### 所有权与删除

编辑和删除使用当前会话解析出的用户号约束 owner_id。collection_item 锁定归属本人的豆列后，才允许增删成员或编辑推荐语。移除成员留下豆列和电影。删除豆列仅连带移除其成员，不影响被收录作品的个人评分。

### 用户关注与好友动态

<a id="t17"></a>

#### T17 用户关注 · `follows`

每行是一条由关注者指向被关注者的有向关系。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| follower_id | bigint | 是 | P F23 | — | 关注发起者，不等于被关注者 |
| followee_id | bigint | 是 | P F24 | — | 关注目标用户 |
| followed_at | timestamptz | 是 | — | 语句时刻 | 建立关注时刻，有限 |

#### 关系的建立与解除

点赞和关注分别通过新增或删除关联记录实现。关注表可直接比较两个用户编号，禁止自关注。判断自点赞需要查询短评作者，因此由触发器检查。点赞表的外键仅引用本站短评表（T12）。

my_feed 按当前关注关系合并已启用作者在架作品的评分和短评，使用 UNION ALL 保留两种事件。按首次发表时间、类型、事件号依次倒序，网站取前 30 条。删评会移除事件，取关会移除该作者的动态。

### 来源、条目和批次

<a id="t18"></a>

#### T18 数据来源 · `sources`

每行是一个来源及其使用范围。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| source_id | bigint | 是 | P | 自增 | 来源标识 |
| source_code | text | 是 | U | — | 来源代号，1–80 字，btrim |
| policy_ref | text | 是 | — | — | 使用范围的说明或引用，1–1,024 字 |
| permitted | boolean | 是 | — | false | 是否开放该来源 |

<a id="t19"></a>

#### T19 来源条目 · `source_records`

每行将一个外部条目固定映射到一部本站作品。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P | 自增 | 稳定的外部条目映射号 |
| source_id | bigint | 是 | U F25 | — | 来源平台 |
| namespace | text | 是 | U | — | 编号所属空间，1–80 字，btrim |
| external_id | text | 是 | U | — | 来源给出的条目号，1–200 字，btrim |
| work_id | bigint | 是 | F26 | — | 所对应的本站作品 |
| locator | text | 是 | — | — | 来源定位串，1–2,048 字 |

<a id="t20"></a>

#### T20 导入批次 · `import_batches`

每行记录一次导入的整体状态。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| batch_id | bigint | 是 | P | 自增 | 导入批次标识 |
| batch_key | text | 是 | U | — | 全局批次键，1–160 字，btrim |
| started_at | timestamptz | 是 | — | 语句时刻 | 批次建立时刻，有限 |
| state | text | 是 | — | pending | 阶段，pending、accepted、failed |

来源代号标识平台，命名空间区分电影、图书等编号体系。同一外部编号在不同命名空间可重复。同一作品也可以对应多个来源条目，不能反向对 work_id 强加唯一约束。

新来源默认关闭。已知身份在新批次导入时，定位串、品类、标题或发行值与映射不一致会报 23514，需核实后处理。pending 批次可变为 accepted 或 failed，终态不能互转或重新开放。

### 条目观测与外部评分

<a id="t21"></a>

#### T21 条目观测 · `record_observations`

每行对应一个外部条目在某批次的观测。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F27 | — | 本次观测的来源条目 |
| batch_id | bigint | 是 | P F28 | — | 所属批次 |
| observed_at | timestamptz | 是 | — | — | 取得数据的时刻，有限 |
| payload_digest | bytea | 是 | — | — | 入库载荷摘要，恰好 32 字节 |

<a id="t22"></a>

#### T22 外部评分快照 · `source_rating_snapshots`

每行是一次条目观测的评分数据。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F29 | — | 外部评分对应的条目 |
| batch_id | bigint | 是 | P F29 | — | 快照所属的批次 |
| score | numeric | 是 | — | — | 来源分数，有限且在上下界内 |
| scale_min | numeric | 是 | — | — | 量表下界，有限且小于上界 |
| scale_max | numeric | 是 | — | — | 量表上界，有限且大于下界 |
| voter_count | bigint | 否 | — | — | 外部评分人数，非负，未知留空 |

#### 同一作品的多次评分观测

条目号与批次号共同定位观测。observed_at 是取得数据的时刻，started_at 是导入批次的建立时刻。补录较早的观测可以产生较大的批次号，故取最新评分时先比较前者。

三个 numeric 列均有严格的有限值检查。下界须小于上界，外部分数可等于端点。人数缺失时保留 NULL，0 明确表示已知为零。导入函数与表级约束共同保证每份快照都能追溯到一次观测。

### 外部短评的身份与版本

<a id="t23"></a>

#### T23 外部短评 · `source_reviews`

每行记录一条外部短评的标识和可见状态。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F30 | — | 外部短评所属条目 |
| comment_key | text | 是 | P | — | 条目内的评论键，1–200 字，btrim |
| visible | boolean | 是 | — | false | 是否允许展示该条外评 |

<a id="t24"></a>

#### T24 外部短评观测 · `review_observations`

每行记录一条外部短评在某次导入时的正文或撤回状态。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F31 F32 | — | 两条复合外键共享的条目号 |
| comment_key | text | 是 | P F32 | — | 评论键，1–200 字，btrim |
| batch_id | bigint | 是 | P F31 | — | 本次观测所属批次 |
| body | text | 否 | — | — | 摘录，1–4,000 字，NULL 表示撤回 |

#### 外部短评的可见性与撤回记录

| 情形 | 数据表现 | 公开读取 |
| --- | --- | --- |
| 尚未开放 | T23.visible 为 false | 即使存在正文也不展示 |
| 本批未采到 | 本批没有该评论的 T24 行 | 先前可用的观测仍可能展示 |
| 明确撤回 | 最新合格观测的 body 为 NULL | 不展示，也不回退到旧正文 |
| 再次出现 | 更新的合格观测含有效正文 | 显示最新正文，仍须通过可见性检查 |

评论键只在条目内标识一条外评。正文可能变更，也可能与另一条摘录相同，因而不能独立充当主键。T24 的两条复合外键保证条目、批次与评论身份相容。

合格观测还要求来源允许、作品在架、批次已接受。同一身份内按观测时刻和批次号倒序。本站短评使用另一套主键和作者关系，外评不进入本站点赞、好友动态或本站短评统计。

<a id="validation"></a>

## 7. 实现与验证

<a id="evidence"></a>

### 结构核对与复现实验

通过只读事务查询 PostgreSQL 14.24 的系统目录，逐表核对 `pj2` 模式中的字段和键，并与建表脚本中的索引、触发器绑定、函数定义和视图名称比对。下表中的路径均相对于仓库根目录。

| 要复核的内容 | 仓库内的实现或证据 |
| --- | --- |
| 关系、约束与索引 | database/init/01_tables.sql 和 01b_title.sql。database/schema.sql 与 scripts/reproduce/install.py 加载同组模块。 |
| 权限和状态 | database/init 下的 02_internal、03_triggers、06_sessions、07_community、07b_social、08_import、09_access 和 10_verify 各 SQL 文件。 |
| 统计和浏览 | database/init/04_statistics.sql、05_public.sql 与 app/catalog.py。评分、短评及社区调用见 app/activity.py、app/community.py。 |
| 导入与复现 | scripts/prepare_top250.py、scripts/import_top250.py、scripts/reproduce/checks.py。七类测试的输入和实测值见 docs/S10_TESTS.md。 |
| 性能与并发 | scripts/bench 中的 cases.py 和 measure.py 对应原实验，search.py 复测片名与标签。并发测试见 scripts/s7_concurrency.py。 |

#### 品类扩展边界

scripts/verify_s8.py 在回滚事务中创建同名图书与音乐。两次错配类型被外键拒绝，页数 0 被 CHECK 拦截。两个作品的均分分别为 5 和 3，混合豆列有 2 项，动态有 4 条。电影目录仍为 10 部，回滚后无合成记录残留。
