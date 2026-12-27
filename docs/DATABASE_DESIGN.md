# 新豆瓣数据库设计

**数据库课程大作业二 · PostgreSQL**

[打开可交互的完整 ER 图](diagrams/final/ER.html) · [查看全图 SVG](diagrams/final/er-all.svg)

> 同一部电影可以有数百万人的豆瓣评分，也可以暂时没有一张本站选票。系统用作品号关联两类信息，分别保存外部观测与用户行为，只用本站有效评分计算均分和榜单。

#### 设计摘要

PostgreSQL 的 pj2 模式以作品和用户为中心。作品主表保存公共属性，三类详情表补充各自的专有信息。评分、短评与标记各有独立的业务键。来源条目和导入批次共同标识一次观测。标签、署名及短评分别汇总，避免连接放大票数。

已部署的电影站提供 10 部影片和 20 条来源短评。数据库还支持图书和音乐，两类扩展仅在隔离事务内验证。实库包含 24 张表、109 个字段、32 条外键和 9 个视图。

#### 阅读索引

| 章节 | 主要内容 | 印刷页码 |
| --- | --- | --- |
| [一  业务与概念模型](#business) | 用户需求、全局 ER 图和三个业务分区 | 2–6 |
| [二  关系模式与规范化](#relations) | 24 个关系、候选键、无损分解与受控冗余 | 7–10 |
| [三  完整性与事务](#integrity) | 生命周期、导入、权限、并发和回滚 | 11–14 |
| [四  评分与查询性能](#statistics) | 统计口径、反例、索引、执行计划与取舍 | 15–19 |
| [五  外键与数据字典](#dictionary) | 32 条引用及 24 张表的逐字段说明 | 20–31 |
| [六  实现与验证](#validation) | 建表路径、查询示例和证据来源 | 32 |

#### 如何查阅一项设计

以“每人每部作品只能有一票”为例。在图 3 找到 T11 评分，经 F12 和 F13 可以追到用户和作品。第 9 页推导候选键，第 26 页列出字段和限制，第 15–16 页说明这项约束如何保证计票准确。

实现基线   PostgreSQL 14.24    /    pj2    /    结构标记 PJ2:24:R2:1，含社区扩展

核对日期   2026 年 12 月 27 日    /    依据最终建表模块、业务代码及只读系统目录快照

<a id="business"></a>

## 一   业务与概念模型

<a id="p2"></a>

### 业务需求与数据边界

> 一次评分只应改变一部作品的本站统计。把评分对象、行为主体和外部数据的身份分清楚，才能判断两行数据应合并、共存还是相互排斥。

#### 从用户操作到数据规则

| 操作 | 需要保存的事实 | 关键规则与读取结果 |
| --- | --- | --- |
| 注册与登录 | 账号、口令哈希、登录会话 | 规范用户名唯一。一个人可有多个会话，退出可撤销当前或全部会话。 |
| 浏览与检索 | 作品、品类详情、署名与标签 | 游客和登录用户都可读有效电影。标题按字面搜索，多个标签取交集。 |
| 个人记录 | 用户与作品之间的标记、评分、短评 | 三种记录可独立存在。只能改删自己的记录，取消标记不撤销评分。 |
| 评分与榜单 | 每人每作当前有效的一票 | 星级只能为 1 至 5 的整数。展示人数、均分和分布，零票作品不上榜。 |
| 豆列与点赞 | 豆列、成员、推荐语和点赞人 | 列表可公开查看，只有所有者可编辑。同一部电影可进不同列表。 |
| 关注与动态 | 有方向的关注及事件发表时刻 | 禁止自关注。只读所关注用户的最近评分和短评，编辑不会置顶。 |
| 数据导入 | 外部身份、来源、批次和观测内容 | 可分辨同一条目的多次观测。外部人数和摘录不生成本站账号。 |

#### 作品的识别粒度

作品号 work_id 标识可独立评分的发行条目。同名、同年或同一导演不意味着是同一条目。标题可修订，版本信息也可能不完整，故不以标题加年份作为唯一键。创作者同样允许重名。

电影页面限定 work_type 为 movie。账号、标签、评分与豆列引用统一作品号，扩展到图书、音乐时可保留行为模型。用户界面和导入样例仍以电影为范围。

#### 检索、分页和展示共用一个作品粒度

标题条件使用绑定参数，转义关键词中的通配符。标签条件用数组包含运算符 @> 求交集。总数和分页查询复用同一条件，按作品号稳定翻页。详情页再单独读取本站短评与外部摘录。

<a id="p3"></a>

### 全局实体关系图

框内 T 编号对应数据字典。连线 F 编号对应[外键矩阵](#dictionary)。靠近某个框的数值，表示另一端一行可关联该框的行数。

![图 1   全部 24 张表和 32 条外键。绿色为作品目录，蓝色为用户社区，棕色为来源与观测。](diagrams/final/er-all.svg)

图 1   全部 24 张表和 32 条外键。绿色为作品目录，蓝色为用户社区，棕色为来源与观测。

例如 F13 表示每条评分指向一部作品，一部作品可以没有评分或有多条评分。虚线 F01–F03 的条件必选性见[目录分区图](#p4)。

<a id="p4"></a>

### 作品目录与品类约束

P 标出主键成员，U 标出唯一约束成员。同一表内相同的 P、U 或 F 编号须合并理解。分区图只列关键字段，完整列集见数据字典。

![图 2   作品、三类详情、创作者和标签。双向引用确保作品品类与详情一致。](diagrams/final/er-catalog.svg)

图 2   作品、三类详情、创作者和标签。双向引用确保作品品类与详情一致。

#### 为什么同时需要两个方向的外键

以电影为例。T02 的主键 work_id 确保一作至多一行电影详情。它的 work_type 固定为 movie，F04 又要求这两个值共同匹配 T01。图书号不能误挂到电影详情。

仅有 F04 时，父表仍可缺少详情。作品进入 active 或 retired 时，数据库把本行作品号写入相应的生成列，F01 要求同号电影详情存在。草稿的反向列可以为空。三个品类按同一规则互斥。

#### 多名创作者和多个标签

T06 的键包含职务，同一人可在一部作品中兼任两职。T08 仅保存作品与标签的配对。给作品增加一个标签不需要重写署名，也不影响已有评分。

<a id="p5"></a>

### 用户行为与社区关系

作品和用户是两个共同端点。把可独立撤销的业务事实分开，避免要求用户先评分才能写短评，也避免删除短评时连同评分一起丢失。

![图 3   用户到作品的多条独立路径。F23 是关注发起者，F24 是目标用户。](diagrams/final/er-community.svg)

图 3   用户到作品的多条独立路径。F23 是关注发起者，F24 是目标用户。

#### 如何区分所有权和参与关系

豆列的 owner_id 指向唯一创建者。成员由豆列号和作品号共同标识，推荐语属于这次收录。点赞由短评号和用户号共同标识，只能指向本站短评。

关注是用户到用户的有向多对多关系。甲关注乙和乙关注甲是两条不同的记录。动态直接读取仍然存在的关系、评分和短评，取消关注后无需另外清理动态表。

<a id="p6"></a>

### 来源条目与观测历史

外部条目、导入批次和短评身份有不同的寿命。用稳定身份保存“是哪一条”，用观测表记录“哪一次看到了什么”。

![图 4   一次观测由来源条目和批次共同定位。两条复合外键在 T24 共享 record_id。](diagrams/final/er-source.svg)

图 4   一次观测由来源条目和批次共同定位。两条复合外键在 T24 共享 record_id。

#### 同一条目的两条历史路径

T19 固定来源身份与本站作品的映射。T21 在每一批次最多记一次该条目的观测。T22 共用 T21 的复合键，因而每次观测至多一份外部评分。当前导入函数为每次成功的条目观测写入一份评分，表结构本身允许暂缺。

T23 保存某个条目内的短评身份和显示开关。T24 必须同时匹配 F31 的条目观测与 F32 的外评身份。即使两个条目恰有相同的评论键，也不能把一个条目的短评接到另一个条目的观测上。

外评撤回用一次正文为 NULL 的新观测表示。外评列表先选每个身份的最新有效观测，再过滤空正文。某次未采到该条外评不等同于撤回。

<a id="relations"></a>

## 二   关系模式与规范化

<a id="p7"></a>

### 作品与账号的关系模式

每行列出物理关系及全部属性。P 对应 PRIMARY KEY，U 对应 UNIQUE。括号内列按数据库约束顺序排列。字段的空值、默认值和外键组另列于第五章。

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

<a id="p8"></a>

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

T17 的两个列位置带有方向。T24 的主键顺序是条目、评论、批次，指向 T21 的外键则只取条目和批次。

<a id="p9"></a>

### 从业务事实推导候选键

> 候选键的判断依据是所有合法状态都必须满足的规则。十条样例中没有遇到重名，不能据此推断标题或姓名具有唯一性。

#### 用一张评分表检验函数依赖

把评分关系记作 R(I, U, W, S, C, M)，分别表示评分号、用户号、作品号、星级、首次发表时间和修改时间。主键和非空唯一约束给出两组决定关系。

```text
I       → U, W, S, C, M
(U, W)  → I, S, C, M
```

从 I 或从 (U, W) 出发，闭包均为 R 的全部属性。一个用户可以评多部作品，同一部作品也可由多人评分，所以 U 或 W 单独都不能决定评分。两个决定项均最小。若只保留代理主键，第二条业务依赖便得不到强制执行。

#### 其余关系的依赖归纳

| 关系 | 决定项与边界 |
| --- | --- |
| T02–T04、T05、T15 | 分别由作品号、创作者号或豆列号决定描述属性。版本标记、ISBN、昵称和豆列名没有唯一承诺。 |
| T07、T09、T10、T18–T20 | 代理主键与另一组非空 U 都能决定整行。T19 的外部身份由来源、命名空间、外部编号三列共同组成。 |
| T11、T12 | 代理主键和用户作品对均为候选键。评分与短评是独立事实，不能由一者推出另一者。 |
| T06、T08、T13、T14、T16、T17 | 联合主键表示参与关系。T08 只有两个键列。T16 的推荐语取决于完整收录关系。 |
| T21–T24 | 同一条目可以有多次观测。T23 的可见性由条目和评论键决定，T24 的正文还依赖批次。 |

T01 由 work_id 决定所有业务属性。T10 的令牌摘要与会话号同为候选键，用户号不能唯一定位一次登录。

<a id="p10"></a>

### 无损分解与受控冗余

#### 拆分署名与标签

设 W 是作品，C 是创作者，R 是职务，G 是标签。如果把它们并成一张表，一部作品的两项署名与三个独立标签需要六行。更改一项署名需修改三处，删除最后一个标签还可能使全部署名消失。

在署名与标签相互独立的业务前提下，W 多值决定 (C, R)，也多值决定 G。单凭 W 无法确定具体署名或标签，因而 W 不构成超键。这两个非平凡多值依赖使原关系违反第四范式，即使该表没有非平凡函数依赖。

分解为署名 (W, C, R) 和标签关系 (W, G)，只需 2 + 3 行。原记录一定能由两个投影连接回来。反向看，同一作品下任意合法署名都能与任意标签搭配，因而连接不会制造伪组合。实际署名表再由 (W, C, R) 决定可选位次。

#### 范式判断与适用条件

| 层次 | 判断依据与实际处理 |
| --- | --- |
| 第一范式 | 单元格只表达一个业务值。标签、署名、短评逐行存储。JSONB 用于函数输入，数组和聚合 JSON 用于视图输出。 |
| 第二范式 | 非主属性依赖完整候选键。例如豆列名称由豆列号决定，保留在 T15。只有成员推荐语和加入时间留在 T16。 |
| 第三范式与 BCNF | 导演姓名随创作者号存于 T05，标签文本随标签号存于 T07。按上一页列明的业务依赖，去掉实现辅助列后，每个非平凡决定项都是超键。 |
| 第四范式的范围 | 上述分解消除已知的独立多值重复。如果业务变成“某个标签只描述某项署名”，则必须保留那项关联，不能再自由组合。 |

#### 物理实现保留的冗余

三类详情的 work_type 由 CHECK 锁定，空集就能决定这个非主属性。因此严格按物理列分析，这三表有第三范式与 BCNF 的例外。保留此列可用复合外键拒绝类型错配。T01 的三个反向引用由数据库生成，应用不能独立改写，可以在事务结束时检查详情是否齐全。

<a id="integrity"></a>

## 三   完整性与事务

<a id="p11"></a>

### 约束与状态迁移

> 单行取值交给 CHECK，同一业务事实的重复由键阻止，跨表引用由外键验证。需要读取旧值、作者或其他表状态时，再使用触发器与受控函数。

#### 从草稿到可浏览条目

插入作品只能从 draft 开始。允许 draft → active、active → retired、retired → active，也允许状态不变。作品号和品类不可修改。下架保留原有身份与相应详情，公开目录只读取 active。

以电影为例，在同一事务依次插入草稿、电影详情并发布。F04 立即检查类型，F01 默认延迟至事务末尾。执行 SET CONSTRAINTS ALL IMMEDIATE 也可提前检查。缺少电影详情或错挂类型会收到 23503，应用不能靠修改状态绕过约束。

#### 13 个行级触发器如何分工

| 触发器或绑定范围 | 事件与验证内容 |
| --- | --- |
| tr_work_state<br>tr_batch_state<br>tr_mapping_fixed | lifecycle 控制作品与批次的插入、更新。来源映射在更新或删除前直接拒绝，避免历史观测指向另一部作品。 |
| tr_ratings_edit<br>tr_reviews_edit | keep_authorship 在更新前只放行星级或正文，数据库重算修改时间并确保不倒退。用户、作品号及发表时间保持不变。 |
| tr_review_likes_guard | 插入和更新前核对目标短评及作者，禁止自赞。不允许通过 UPDATE 把赞转给其他人或其他短评。 |
| tr_sessions_guard<br>tr_users_disable | 新会话必须属于已启用账号。已有会话只能被撤销，撤销时间不能反改。启用变为停用后撤销全部未撤销会话。 |
| tr_in_ 系列 5 个 | 来源条目和外评身份在插入前核对来源。条目观测、评分快照、外评观测还须属于待处理批次，已有观测禁止更新和删除。 |

实库 64 个 CHECK、24 个主键、9 个 UNIQUE 和 32 个外键共 129 项。92 个 NOT NULL 列另计，生成列与默认值不重复计入约束总数。

<a id="p12"></a>

### 清洗样例与幂等导入

> 外部编号只在其来源和命名空间内有意义。导入时先确定外部条目身份，再识别观测批次，最后核对同批次的内容是否一致。

#### 从一条实际样例追踪到关系表

以《肖申克的救赎》为例。导入时按来源、电影命名空间和外部编号定位作品，分别写入发行日期、片长、导演署名和标签关联。详情页的评分及评价人数随本次观测写入 T22。本站首位用户打分之前，T11 中该片的记录数仍为零。

榜单 DOM 取得 10 个条目，1 部详情来自手动保存的 HTML，另 9 部来自选定的已打开页面。清洗文件保留多上映日期及来源，作品表只保存选定的发行值。8 条详情直接提供 2–10 量表，另 2 条只沿用同来源一致的量表边界，分数与人数取各条实际记录。

#### 同一事务内的处理顺序

| 环节 | 判定和动作 |
| --- | --- |
| 锁定来源与批次 | import_work 要求 READ COMMITTED。先锁定已准入来源，再按 batch_key 创建或取得批次并加行锁，减少两个导入者重复创建作品的机会。 |
| 解析身份 | 用 (source_id, namespace, external_id) 查 T19。新身份经 new_draft 建草稿、相应详情、署名和标签。已知身份沿用原 work_id。 |
| 核对重放 | 同条目同批次时比较 observed_at 与 JSONB 文本转换为 UTF-8 后的 SHA-256 摘要。两者均相同返回原号，冲突报 23505。 |
| 追加与发布 | 新观测只能进入 pending。接受或失败后批次关闭。管理角色验收、发布并设置外评可见性。本次 1 + 9 两组在一个事务内提交。 |

#### 入库验收

两部电影经已核实的创作者身份复用同一导演，10 条署名共对应 9 位导演。实测另有 16 个标签、32 条标签关联、10 项外部评分及 20 条外部短评。同输入重放后未新增重复记录。末条外部分数改为 11 的失败测试返回 23514，两组全部回滚。

<a id="p13"></a>

### 角色权限与读取边界

> 网站只需公开目录、当前会话信息和受限的写入入口。导入者需要核对批次，管理者需要控制发布。为此将对象所有权、函数执行权和业务调用权分开。

#### 六个核心非登录角色

| 角色 | 权限范围 |
| --- | --- |
| pj2_owner | 拥有基础表、视图及两项内部函数。应用不使用对象所有者身份。 |
| pj2_guard | 持有 24 个 SECURITY DEFINER 函数。代码限定对象模式名，固定 search_path 为 pg_catalog、pg_temp。内部辅助函数不向应用开放。 |
| pj2_app | 查询 8 个公开视图。可执行 12 个入口，覆盖个人信息、记录、网络、动态、互动、状态、豆列、关注和本人点赞。不能直接读写评分表。 |
| pj2_auth_writer | 仅通过 register_account、login_lookup、issue_session 和 logout 注册、查验登录信息、签发和撤销会话。 |
| pj2_ingest | 执行 import_work 并读取 v_import_receipts。按身份、摘要及关系核对导入结果，回执不含短评正文。 |
| pj2_admin | 读取回执，执行 visibility。按列管理来源许可、批次和作品状态、账号启用及外评显示。不授予读取口令或会话摘要的权限。 |

#### 公开视图分别回答哪些问题

v_catalog 汇总作品、标签、署名和短评数。v_work_tags 展开作品与标签的配对。v_stats 提供本站票数。v_reference 和 v_external_reviews 分别提供可用的外部评分和短评。

v_reviews 按短评号统计点赞，停用作者隐去用户号，昵称显示“已停用用户”。v_people 仅显示已启用者。v_collections 保留已启用用户的空豆列，只展开仍在架的成员。9 个视图均设置 security_barrier。

本地启动器为应用和认证准备两条独立连接。每个事务检查当前角色、会话身份及目标库。受信任的启动器管理连接身份。原初始化入口另有 pj2_migrate 迁移角色，不参与网站请求，隔离复现只建六个核心角色。

<a id="p14"></a>

### 并发写入与一致读取

#### 用数据库唯一键裁决竞争

两个事务可能都读到“尚未点赞”。写入时，共同的 (review_id, user_id) 主键会让后写者等待未提交的同键行。先写者提交后，另一条插入以 23505 失败。若先写者回滚，等待者可继续尝试。页面预检查只能改善反馈。

| 双连接实测 | 竞争的键 | 等待次数 | 提交 / 冲突 | 最终行数 |
| --- | --- | --- | --- | --- |
| 豆列加片 | 豆列号、作品号 | 1 | 1 / 1 | 1 |
| 短评点赞 | 短评号、用户号 | 1 | 1 / 1 | 1 |
| 关注用户 | 发起人、目标用户 | 1 | 1 / 1 | 1 |

社区测试实际使用两个 PostgreSQL 写者，合计观察到 3 次等待。复现测试另以并发 HTTP 重复打分，响应 303 和 409。后者复用应用连接，单独验证请求处理和错误映射。

#### 锁定对象与操作主体

常规写入采用 READ COMMITTED。actor 通过摘要识别用户，锁定账号和有效会话。退出先用 FOR UPDATE 锁住账号再撤销会话。停用账号要求同一隔离级别，以免漏掉刚签发的会话。

评分前锁定在架作品，改删限定当前用户与作品。更改成员先锁定本人豆列。点赞对短评取 FOR KEY SHARE，避免与删除冲突。改分未设版本号，同一用户的后续合法修改可覆盖前值。

```sql
UPDATE pj2.ratings SET stars=val::numeric WHERE user_id=u AND work_id=w;
```

取自 interact 的改分分支。u 来自已验证的会话。没有本人记录时函数报 42501，即使知道别人的作品号，也无法指定另一个评分人。

#### 一个页面使用同一快照

多查询页面采用 REPEATABLE READ，避免在分页总数与明细之间读入新提交的记录。游客查询可设 READ ONLY。登录态需通过 FOR SHARE 校验会话，因而不把该事务设成只读。

实测非法外键返回 23503，自赞和自关注返回 23514，应用直接读取评分表返回 42501。故意让后续语句失败，前序写入随整笔事务回滚。序列号可能留有空缺。

<a id="statistics"></a>

## 四   评分与查询性能

<a id="p15"></a>

### 从一人一票计算本站评分

> 评分表只保存当前票。新增插入一行，改分更新原行，撤销删除原行。平均分、人数和五档计数均由视图实时计算，作品表无需维护另一份统计值。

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

摘自 database/init/04_statistics.sql 的 v_stats。输出每部在架作品一行。s1 至 s5 依次为一星至五星人数。

#### 零票、并列与可见性

同一用户与作品的组合唯一，星级非空，因此组内行数等于评分人数。五档计数之和等于人数。有人评分时，均分等于各星级与该档人数的乘积之和除以总人数。无票时左连接仍保留作品，人数及五档补零，均分保留 NULL，页面显示“暂无本站评分”。

高分榜只选有票的电影。先按数据库返回的 mean_score 降序，再按 votes 降序，最后按 work_id 升序。页面显示精度不参与排序。停用账号保留已发表的评分，作品下架后不再进入该视图。

#### 外部初始评分单列展示

v_reference 只选来源允许、作品在架、批次已接受的快照。每个来源条目按观测时间和批次号降序取首条。电影页再按指定来源和命名空间选择，观测时间相同时优先较大条目号。外部评分、量表与人数单列，始终不参与本站均分。

<a id="p16"></a>

### 为什么均分正确仍可能算错票数

#### 三张选票的连接反例

实验给同一作品安排 5、5、2 三张选票，另有两个标签和两条短评。直接连接三组明细，每张票都会出现 2 × 2 次。原本 3 人合计 12 星的结果，变成了 12 行合计 48 星。

| 处理方法 | 计数 | 星数合计 | 平均分 | 判断 |
| --- | --- | --- | --- | --- |
| 先按作品聚合 | 3 | 12 | 4 | 与独立选票一致 |
| 直接连接后聚合 | 12 | 48 | 4 | 均值碰巧相等，人数扩大四倍 |
| 按分值 DISTINCT | 2 | 7 | 3.5 | 两位用户的五星被合并 |

相同的重复倍数在除法中抵消。若另一部作品只有一张一星票且只出现一次，合并后均分变为 49/13，正确按票计算应为 13/4。即使仅看一部作品，让五星和一星两张票分别匹配三行与一行，均分也会从 3 偏到 4。对零票作品，外连接产生的占位行会让 COUNT(*) 返回 1。

目录视图先用 v_stats 得到一作一行，再各自收集署名、标签和短评数量。短评视图按该短评独立计赞。这样增加一个标签、一次点赞或一条外评都不会改动选票的权重。

#### 评分增删改的六次实测

| 步骤 | 人数 | 均分 | 一星 | 二星 | 三星 | 四星 | 五星 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 甲打 5 星 | 1 | 5 | 0 | 0 | 0 | 0 | 1 |
| 乙打 1 星 | 2 | 3 | 1 | 0 | 0 | 0 | 1 |
| 丙丁戊打 2、3、4 星 | 5 | 3 | 1 | 1 | 1 | 1 | 1 |
| 甲改为 2 星 | 5 | 2.4 | 1 | 2 | 1 | 1 | 0 |
| 甲撤销 | 4 | 2.5 | 1 | 1 | 1 | 1 | 0 |
| 其他人也撤销 | 0 | NULL | 0 | 0 | 0 | 0 | 0 |

复现测试 T6 在同一部测试电影上逐次核对原始票、视图及页面，六次结果均与上表一致。第五步总星数为 10，4 人均分 2.5。外部评分始终未变。

<a id="p17"></a>

### 从查询条件确定索引列序

45 个索引均为 B-tree。24 个主键与 9 个唯一约束已提供唯一索引，包括用户名、标签名、用户作品对和点赞关系。下表列出另外 12 个索引。未标 DESC 的键为升序。

| 表号 | 索引名 | 键列、附带列及条件 | 主要用途 |
| --- | --- | --- | --- |
| T01 | ix_works_type_page | work_type, work_id<br>WHERE state='active' | 在架目录按品类分页 |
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

#### 为什么需要相反方向的索引

作品标签主键先列 work_id，便于取出该作品的所有标签。按 tag_id 筛电影时需要相反方向。关注表同理，主键查“我关注谁”，新增索引查“谁关注我”。外键本身不代表引用列已拥有合适的前导索引。

INCLUDE 中的 stars 供读取使用，不参与查找顺序。会话部分索引仅排除已撤销行，到期时间仍须检查。未为每个外键机械增加索引，低频的反向检查可能仍需扫描。

<a id="p18"></a>

### 执行计划如何解释耗时差异

独立实验库使用 100、1,000、10,000 部合成作品。基线只保留约束索引。单列组在基线上增加标题、标签号、评分和短评各自的作品号与用户号共 6 个单列索引。项目组在基线上增加[索引表](#p17)的 12 个索引。每组查询预热 1 轮，正式执行 11 轮。

![图 5   万部规模的执行时间中位数，单位为毫秒。各小图独立从零起算，只在同一小图内比较条长。](diagrams/final/plan-time.svg)

图 5   万部规模的执行时间中位数，单位为毫秒。各小图独立从零起算，只在同一小图内比较条长。

样本含 121,946 张票、31,988 条短评和 27,005 个标签关联。EXPLAIN 记录 ANALYZE、BUFFERS、WAL 和 JSON 计划。共 2,376 份计划，根节点共享读入块均为零，结果反映热缓存条件。

#### 从扫描、排序到连接

规模从百部增至万部时，评分点查的基线由 0.318 增至 11.547 ms，项目组由 0.056 变为 0.057 ms。万部基线顺序扫描过滤 121,934 行，项目组以 Index Only Scan 命中 12 张票，回表 0 次，根节点命中块中位数由 1,140 降至 4。单列组也只需 0.062 ms，主要收益来自以作品号定位。持续写入后回表情况可能改变。

热门作品的 2,000 条短评在单列组中先取出再排序。项目组按作品号、发表时间和短评号有序读取，取得 5 行即停。稀有标签命中 10 部，采用 Nested Loop。热门标签命中 6,000 部，转为 Merge Join。

#### 为什么没有单独的标题索引

等值匹配时，标题单列索引将耗时从 2.290 降至 0.039 ms。网站使用 ILIKE 包含搜索，关键词两侧均有通配符，实验仍为顺序扫描。当前保留字面关键词语义，未在正式模式中部署这个实验索引。

<a id="p19"></a>

### 索引成本与统计的更新时机

#### 写入需要付出多少代价

| 万部规模的指标 | 仅约束 | 单列组 | 项目组 |
| --- | --- | --- | --- |
| 索引数量 | 33 | 39 | 45 |
| 索引空间（MiB） | 11.66 | 15.09 | 25.02 |
| 插入 100 票（ms） | 1.366 | 2.359 | 2.082 |
| 改分 100 票（ms） | 3.306 | 4.144 | 3.856 |
| 插入 WAL（字节） | 24,858 | 37,960 | 40,642 |
| 改分 WAL（字节） | 31,202 | 44,168 | 47,796 |

项目组比基线多占约 13.36 MiB。改分涉及覆盖索引所含的星级，写前日志量随之增加。全量统计仍要处理所有选票，项目组聚合出 9,999 个有票作品，再补回 1 个零票作品。全量用时 153.187 ms，点查收益不能外推到全表。

#### 新增、改分和撤销后，何时能读到新值

| 动作 | 实时均分 | 刷新前快照 | 增量均分 | 全量刷新（ms） |
| --- | --- | --- | --- | --- |
| 首次打 5 星 | 5 | NULL | 5 | 106.971 |
| 改为 2 星 | 2 | 5 | 2 | 115.748 |
| 撤销 | NULL | 2 | NULL | 107.271 |

同一事务内，实时视图与增量桶都反映了刚写入的票，物化快照要刷新后才相同。表中刷新时间为客户端计时中位数。增量实验只手工维护固定轨迹，尚不能证明通用并发维护的正确性。电影站保留实时视图，不另存人数或均分。

#### 尚未部署的查询改写

以单个稀有标签筛选编号，目录数组判定为 453.639 ms，按同名标签用 EXISTS 为 2.593 ms。两者得到相同的 10 个编号，但尚未覆盖多标签、应用权限和整页投影。好友动态分支限量为 41.463 ms，原写法为 39.025 ms，保留原查询。

<a id="dictionary"></a>

## 五   外键与数据字典

<a id="p20"></a>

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

例如删除本站短评会通过 F16 删除相应点赞。该用户的星级存于 T11，没有指向短评的外键，所以不会随短评消失。

<a id="p21"></a>

### 外键矩阵（社区与外部观测）

F17 延续[F16](#p20) 的点赞关系。F23 与 F24 指向同一个用户表，但两个角色不同。F29 和 F31 共同依赖本批次的条目观测，F32 另行约束评论身份。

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

#### 何时阻止删除

共 8 条 CASCADE、21 条 RESTRICT 和 3 条 NO ACTION。删除豆列时，F21 级联删除成员，作品行不受影响。F22 则阻止删除仍被豆列收录的作品。仍有来源映射、评分或关注关系时，父行同样受到相应的 RESTRICT 保护。

外键动作说明结构上的引用规则。应用能否发起删除还取决于它被授予的函数、函数内的所有权检查和触发器。作品下架、用户停用和外评隐藏均通过状态表达。

<a id="p22"></a>

### 作品主表与字典读法

#### T01   作品   works

每行是一部具有独立评分身份的发行条目。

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

#### 如何读取字段定义

“非空”标明数据库是否禁止 NULL。非空字段可以由默认值或数据库生成。P、U 分别标识主键和唯一约束，F 编号定位[外键矩阵](#dictionary)中的引用。每张表内相同标识须合并读取。破折号表示无对应键或未声明默认值。

“自增”为 GENERATED ALWAYS AS IDENTITY。“生成”为存储生成列。“语句时刻”为 statement_timestamp()。timestamptz 为带时区时间戳，有限值排除正负无穷。

长度按字符计。标有“字”的文本须含至少一个非空白字符。标有 btrim 的值还须与 btrim(值) 相同，即首尾无普通空格。职务和用户名的特殊规则见各自表下方。可空列有值时也受限制。

#### 发行精度与条件列

发行值允许 YYYY、YYYY-MM 和 YYYY-MM-DD，年份为 1000 至 9999。月份须有效，完整日期再交给 make_date 验证。只知道年份时保留年份，不补造 1 月 1 日。

每个 required 列只在本品类且状态为 active 或 retired 时取 work_id，其他情况下为 NULL。三列中至多一列有值。

<a id="p23"></a>

### 三种作品详情

#### T02   电影详情   movie_details

每行补充一部电影的专属属性。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F04 | — | 沿用作品号，每部电影至多一行 |
| runtime_min | integer | 否 | — | — | 片长，以分钟计，正整数 |
| cut_label | text | 否 | — | — | 剪辑版本说明，1–240 字 |
| work_type | text | 是 | F04 | movie | 品类标记，仅 movie |

#### T03   图书详情   book_details

每行补充一种图书版本的专属属性。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F05 | — | 沿用作品号，每本书至多一行 |
| isbn | text | 否 | — | — | 书号原文，1–240 字 |
| publisher | text | 否 | — | — | 出版社，1–240 字 |
| edition | text | 否 | — | — | 版次，1–240 字 |
| pages | integer | 否 | — | — | 页数，正整数 |
| work_type | text | 是 | F05 | book | 品类标记，仅 book |

#### T04   音乐详情   music_details

每行补充一项音乐发行的专属属性。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F06 | — | 沿用作品号，每项音乐至多一行 |
| label_name | text | 否 | — | — | 厂牌，1–240 字 |
| medium | text | 否 | — | — | 发行介质，1–240 字 |
| work_type | text | 是 | F06 | music | 品类标记，仅 music |

详情以作品号共享身份。对应的 work_type 既有默认值，又有固定值检查，显式传入错误品类仍会失败。未知片长、页数或介质可空，正数检查排除用 0 表示未知的做法。

ISBN 按来源原文保存，仅限制长度及非空白。现有模型不假定每个版本都有规范书号，也未设置书号唯一约束。

<a id="p24"></a>

### 创作者、职务与标签

#### T05   创作者   creators

每行是一个可被多部作品引用的署名主体。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| creator_id | bigint | 是 | P | 自增 | 创作者标识，允许同名 |
| name | text | 是 | — | — | 署名主体名称，1–160 字 |
| kind | text | 是 | — | — | 主体类别，person、group |

#### T06   作品署名   work_credits

每行记录一位创作者在一部作品中的一项职务。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F07 | — | 署名所属作品 |
| creator_id | bigint | 是 | P F08 | — | 参与署名的个人或团体 |
| role | text | 是 | P | — | 单一职务，1–48，详见下文 |
| position | integer | 否 | — | — | 展示顺序，正整数，可并列 |

#### T07   标签   tags

每行是一项可复用的规范标签。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| tag_id | bigint | 是 | P | 自增 | 标签标识 |
| tag_key | text | 是 | U | — | 规范标签，1–80 字，btrim |

#### T08   作品标签   work_tags

每行将一个标签赋予一部作品。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| work_id | bigint | 是 | P F09 | — | 被归类的作品 |
| tag_id | bigint | 是 | P F10 | — | 附加的一个标签 |

职务列限制为 1 至 48 个字符，首尾不能有普通空格，内容不能含英文逗号、中文逗号或顿号。兼任导演与编剧需要两行。该检查仍允许部分其他空白字符。

署名按职务、位次、创作者号排序，空位次靠后。标签按文本和标签号排序，联合主键防止重复关联。

<a id="p25"></a>

### 账号与持久化会话

#### T09   用户   users

每行对应一个本站账号。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| user_id | bigint | 是 | P | 自增 | 本站用户标识 |
| username_key | text | 是 | U | — | 规范登录名，1–64，详见下文 |
| nickname | text | 是 | — | — | 公开昵称，1–80 字，可重名 |
| password_hash | text | 是 | — | — | 口令哈希，1–512 字，限前缀 |
| registered_at | timestamptz | 是 | — | 语句时刻 | 注册时刻，有限 |
| enabled | boolean | 是 | — | true | 账号是否启用 |

#### T10   登录会话   sessions

每行记录一次登录及其有效期。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| session_id | bigint | 是 | P | 自增 | 单次登录的会话标识 |
| user_id | bigint | 是 | F11 | — | 会话所属账号 |
| token_digest | bytea | 是 | U | — | 令牌摘要，恰好 32 字节 |
| issued_at | timestamptz | 是 | — | 语句时刻 | 签发时刻，有限 |
| expires_at | timestamptz | 是 | — | — | 到期时刻，有限且晚于签发 |
| revoked_at | timestamptz | 否 | — | — | 撤销时刻，有限且不早于签发 |

#### 用户名、口令与令牌的不同职责

应用先对登录名做 NFKC 规范化与大小写折叠，再做一次 NFKC 和首尾去空白。数据库禁止空白字符和控制字符，并对结果判重。昵称可重复，公开页面用用户号区分同名者。

应用使用 Argon2id 生成和校验口令哈希。数据库检查长度和 $argon2id$ 前缀，格式前缀不保证口令正确。会话只保存令牌的 SHA-256 摘要，签发时设 8 小时有效期。撤销时间为空仍须检查是否到期和账号是否启用。

<a id="p26"></a>

### 评分与本站短评

#### T11   评分   ratings

每行是一个用户对一部作品当前有效的一票。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| rating_id | bigint | 是 | P | 自增 | 当前评分记录标识 |
| user_id | bigint | 是 | U F12 | — | 评分用户 |
| work_id | bigint | 是 | U F13 | — | 被评分作品 |
| stars | numeric | 是 | — | — | 星级，1 至 5 的整数 |
| created_at | timestamptz | 是 | — | 语句时刻 | 首次发表时刻，有限 |
| updated_at | timestamptz | 是 | — | 语句时刻 | 最近修改，有限且不早于发表 |

#### T12   短评   reviews

每行是一个用户对一部作品当前保留的一条短评。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| review_id | bigint | 是 | P | 自增 | 短评标识，也是点赞目标 |
| user_id | bigint | 是 | U F14 | — | 发表短评的用户 |
| work_id | bigint | 是 | U F15 | — | 被评论作品 |
| body | text | 是 | — | — | 本站短评正文，1–4,000 字 |
| created_at | timestamptz | 是 | — | 语句时刻 | 首次发表时刻，有限 |
| updated_at | timestamptz | 是 | — | 语句时刻 | 最近修改，有限且不早于发表 |

#### 重复提交与修改走不同操作

星级采用 numeric，CHECK 要求 stars BETWEEN 1 AND 5 且 stars = trunc(stars)。这样 2.5 仍按小数接受检查，不会因为先转换成整数而进入合法范围。函数还要求输入为单个 1 至 5 的数字字符。

同一用户再次新增同作评分或短评会触发唯一冲突。改分、改文只操作原有行。评分和短评的 U 各自在本表内生效，用户可以只写短评而不给星级。更新保留首次发表时间，点赞也仍指向同一短评号。

<a id="p27"></a>

### 点赞、标记和关注

#### T13   短评点赞   review_likes

每行是一个用户给一条本站短评的一次有效点赞。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| review_id | bigint | 是 | P F16 | — | 获赞的本站短评 |
| user_id | bigint | 是 | P F17 | — | 点赞人，触发器排除作者 |
| liked_at | timestamptz | 是 | — | 语句时刻 | 点赞时刻，有限 |

#### T14   用户标记   user_work_status

每行是一个用户对一部作品的当前标记。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| user_id | bigint | 是 | P F18 | — | 标记人 |
| work_id | bigint | 是 | P F19 | — | 被标记作品 |
| status | text | 是 | — | — | 当前状态，want、doing、done |
| changed_at | timestamptz | 是 | — | 语句时刻 | 最近状态变化时刻，有限 |

#### T17   用户关注   follows

每行是一条由关注者指向被关注者的有向关系。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| follower_id | bigint | 是 | P F23 | — | 关注发起者，不等于被关注者 |
| followee_id | bigint | 是 | P F24 | — | 关注目标用户 |
| followed_at | timestamptz | 是 | — | 语句时刻 | 建立关注时刻，有限 |

#### 关系的建立与解除

点赞与关注均通过插入或删除一条边来切换。自关注可由同一行两列比较拦截。自点赞需要查短评作者，交给触发器。点赞外键只指向 T12，外评编号不属于该入口。

want、doing、done 在电影页对应想看、在看、看过。set_status 按用户号与作品号插入或更新，传入空状态时删除原标记。评分、短评的存在与标记无关。

my_feed 按当前关注关系合并已启用作者在架作品的评分和短评，使用 UNION ALL 保留两种事件。按首次发表时间、类型、事件号依次倒序，网站取前 30 条。删评会移除事件，取关会移除该作者的动态。

<a id="p28"></a>

### 豆列和收录关系

#### T15   豆列   collections

每行保存一个用户创建的豆列。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| collection_id | bigint | 是 | P | 自增 | 豆列标识 |
| owner_id | bigint | 是 | F20 | — | 创建者，也是管理者 |
| name | text | 是 | — | — | 豆列名称，1–160 字 |
| description | text | 是 | — | — | 豆列简介，1–2,000 字 |
| created_at | timestamptz | 是 | — | 语句时刻 | 创建时刻，有限 |

#### T16   豆列成员   collection_items

每行是豆列与作品的一次收录关系。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| collection_id | bigint | 是 | P F21 | — | 所属豆列 |
| work_id | bigint | 是 | P F22 | — | 被收录的作品 |
| reason | text | 否 | — | — | 可选推荐语，1–1,000 字 |
| added_at | timestamptz | 是 | — | 语句时刻 | 加入时刻，有限 |

#### 推荐语应该放在哪里

同一部电影可以同时出现在“周末观影”和“电影配乐”两个豆列。前者可以推荐剧情，后者可以强调音乐。推荐语只随这一次收录而变化，由 (collection_id, work_id) 共同决定。成员键中没有创建者，避免重复存储豆列所有者。

同名豆列允许存在。空豆列也是合法对象。v_collections 从豆列左连接在架成员，统计可见电影数应取 COUNT(work_id)，否则没有可见成员的豆列也会被算成一部。

#### 所有权与删除

编辑和删除使用当前会话解析出的用户号约束 owner_id。collection_item 锁定归属本人的豆列后，才允许增删成员或编辑推荐语。移除成员留下豆列和电影。删除豆列仅连带移除其成员，不影响被收录作品的个人评分。

<a id="p29"></a>

### 来源、条目和批次

#### T18   数据来源   sources

每行是一个来源及其使用范围。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| source_id | bigint | 是 | P | 自增 | 来源标识 |
| source_code | text | 是 | U | — | 来源代号，1–80 字，btrim |
| policy_ref | text | 是 | — | — | 使用范围的说明或引用，1–1,024 字 |
| permitted | boolean | 是 | — | false | 是否开放该来源 |

#### T19   来源条目   source_records

每行将一个外部条目固定映射到一部本站作品。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P | 自增 | 稳定的外部条目映射号 |
| source_id | bigint | 是 | U F25 | — | 来源平台 |
| namespace | text | 是 | U | — | 编号所属空间，1–80 字，btrim |
| external_id | text | 是 | U | — | 来源给出的条目号，1–200 字，btrim |
| work_id | bigint | 是 | F26 | — | 所对应的本站作品 |
| locator | text | 是 | — | — | 来源定位串，1–2,048 字 |

#### T20   导入批次   import_batches

每行记录一次导入的整体状态。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| batch_id | bigint | 是 | P | 自增 | 导入批次标识 |
| batch_key | text | 是 | U | — | 全局批次键，1–160 字，btrim |
| started_at | timestamptz | 是 | — | 语句时刻 | 批次建立时刻，有限 |
| state | text | 是 | — | pending | 阶段，pending、accepted、failed |

来源代号标识平台，命名空间区分电影、图书等编号体系。同一外部编号在不同命名空间可重复。同一作品也可以对应多个来源条目，不能反向对 work_id 强加唯一约束。

新来源默认关闭。已知身份在新批次导入时，定位串、品类、标题或发行值与映射不一致会报 23514，需核实后处理。pending 批次可变为 accepted 或 failed，终态不能互转或重新开放。

<a id="p30"></a>

### 条目观测与外部评分

#### T21   条目观测   record_observations

每行对应一个外部条目在某批次的观测。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F27 | — | 本次观测的来源条目 |
| batch_id | bigint | 是 | P F28 | — | 所属批次 |
| observed_at | timestamptz | 是 | — | — | 取得数据的时刻，有限 |
| payload_digest | bytea | 是 | — | — | 入库载荷摘要，恰好 32 字节 |

#### T22   外部评分快照   source_rating_snapshots

每行是一次条目观测的评分数据。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F29 | — | 外部评分对应的条目 |
| batch_id | bigint | 是 | P F29 | — | 快照所属的批次 |
| score | numeric | 是 | — | — | 来源分数，有限且在上下界内 |
| scale_min | numeric | 是 | — | — | 量表下界，有限且小于上界 |
| scale_max | numeric | 是 | — | — | 量表上界，有限且大于下界 |
| voter_count | bigint | 否 | — | — | 来源计票数，非负，未知留空 |

#### 同一条电影可以出现多组评分

条目号与批次号共同定位观测。observed_at 是取得数据的时刻，started_at 是导入批次的建立时刻。补录较早的观测可以产生较大的批次号，故取最新评分时先比较前者。

三个 numeric 列均有严格的有限值检查。下界须小于上界，外部分数可等于端点。人数缺失时保留 NULL，0 明确表示已知为零。导入函数与表级约束共同保证每份快照都能追溯到一次观测。

每次观测同时保存来源显示的分值、量表上下界及评价人数。本站一至五星的统计只计算本站用户的有效选票，外部评分与人数单独展示。

<a id="p31"></a>

### 外部短评的身份与版本

#### T23   外部短评   source_reviews

每行保存条目内一个外评身份的可见性。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F30 | — | 外部短评所属条目 |
| comment_key | text | 是 | P | — | 条目内的评论键，1–200 字，btrim |
| visible | boolean | 是 | — | false | 是否允许展示该条外评 |

#### T24   外部短评观测   review_observations

每行是一个外评在某批次的正文或撤回事实。

| 字段 | 类型 | 非空 | 键组 | 默认 | 含义与限制 |
| --- | --- | --- | --- | --- | --- |
| record_id | bigint | 是 | P F31 F32 | — | 两条复合外键共享的条目号 |
| comment_key | text | 是 | P F32 | — | 评论键，1–200 字，btrim |
| batch_id | bigint | 是 | P F31 | — | 本次观测所属批次 |
| body | text | 否 | — | — | 摘录，1–4,000 字，NULL 表示撤回 |

#### 可见、未采到与已撤回

| 情形 | 数据表现 | 公开读取 |
| --- | --- | --- |
| 尚未开放 | T23.visible 为 false | 即使存在正文也不展示 |
| 本批未采到 | 本批没有该评论的 T24 行 | 先前可用的观测仍可能展示 |
| 明确撤回 | 最新合格观测的 body 为 NULL | 不展示，也不回退到旧正文 |
| 再次出现 | 更新的合格观测含有效正文 | 显示最新正文，仍须通过可见性检查 |

评论键只在条目内标识一条外评。正文可能变更，也可能与另一条摘录相同，因而不能独立充当主键。T24 的两条复合外键保证条目、批次与评论身份相容。

合格观测还要求来源允许、作品在架、批次已接受。同一身份内按观测时刻和批次号倒序。本站短评使用另一套主键和作者关系，外评不进入本站点赞、好友动态或本站短评统计。

<a id="validation"></a>

## 六   实现与验证

<a id="p32"></a>

### 结构核对与复现实验

结构基线来自 PostgreSQL 14.24 的 pj2 模式。通过只读事务取得系统目录，逐表核对字段和键，并与建表模块、索引、触发器绑定、函数体和视图名称比对。项目使用的 SQL 与测试入口如下，路径均相对于仓库根目录。

| 要复核的内容 | 仓库内的实现或证据 |
| --- | --- |
| 关系、约束与索引 | database/init/01_tables.sql。初始化入口为 database/schema.sql，隔离复现使用 scripts/reproduce/install.py 加载同组模块。 |
| 权限和状态 | database/init 下的 02_internal、03_triggers、06_sessions、07_community、07b_social、08_import、09_access 和 10_verify 各 SQL 文件。 |
| 统计和浏览 | database/init/04_statistics.sql、05_public.sql 与 app/catalog.py。评分、短评及社区调用见 app/activity.py、app/community.py。 |
| 导入与复现 | scripts/prepare_top250.py、scripts/import_top250.py、scripts/reproduce/checks.py。七类测试的输入和实测值见 docs/S10_TESTS.md。 |
| 性能与并发 | scripts/bench/README.md 说明独立实验库及采样方法。查询见 cases.py，执行计划采样见 measure.py。独立写者测试见 scripts/s7_concurrency.py。 |

#### 用应用可读视图检查票数和均分

```sql
SELECT work_id FROM pj2.v_stats
WHERE votes <> s1 + s2 + s3 + s4 + s5
   OR mean_score IS DISTINCT FROM
      (s1 + 2*s2 + 3*s3 + 4*s4 + 5*s5)::numeric / NULLIF(votes, 0);
```

正常应返回零行。这项检查能验证各输出之间的一致性，但同倍数复制仍可能通过。独立实验另用 Python 对原始票逐张累加，九组累计比对 33,300 个作品结果，包含零票和各档计数。

#### 品类扩展边界

scripts/verify_s8.py 在回滚事务中创建同名图书与音乐。两次错配类型被外键拒绝，页数 0 被 CHECK 拦截。两个作品的均分分别为 5 和 3，混合豆列有 2 项，动态有 4 条。电影目录仍为 10 部，回滚后无合成记录残留。
