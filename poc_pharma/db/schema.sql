--  系统数据库结构
--  单企业实例


--  ===== 1. 产品表 =====
CREATE TABLE IF NOT EXISTS products (
    product_id      VARCHAR(20) PRIMARY KEY,
    product_name    VARCHAR(200) NOT NULL,
    generic_name    VARCHAR(200),
    brand_name      VARCHAR(200),
    category        VARCHAR(50) NOT NULL,
    spec            VARCHAR(100),
    approval_no     VARCHAR(50),
    manufacturer    VARCHAR(200),
    stock           INT DEFAULT 0,
    description     TEXT,
    status          VARCHAR(16) DEFAULT 'on_sale',  --  on_sale / off_shelf(临时下架) / discontinued(停售)
    off_shelf_until DATE,                           --  临时下架到期自动回到在售（空=人手改回）
    unit            VARCHAR(16) DEFAULT '',         --  计价单位（盒/瓶/件·空=不显示·价格补充）
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);
CREATE INDEX IF NOT EXISTS idx_products_name ON products(product_name);
-- 存量库补列(幂等·运行时 db_client.ensure_price_schema 也会幂等补)：
ALTER TABLE products ADD COLUMN IF NOT EXISTS unit VARCHAR(16) DEFAULT '';

--  ===== 2. 客户表 =====
CREATE TABLE IF NOT EXISTS customers (
    customer_id     VARCHAR(20) PRIMARY KEY,
    customer_name   VARCHAR(200) NOT NULL,
    customer_type   VARCHAR(20) NOT NULL,
    tier            VARCHAR(10) DEFAULT 'C',
    contact_person  VARCHAR(50),
    contact_phone   VARCHAR(20),
    address         VARCHAR(500),
    province        VARCHAR(50),
    is_vip          BOOLEAN DEFAULT FALSE,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    last_contact_at TIMESTAMPTZ,              --  最近一次真联系（跟进留痕/拜访登记）·NULL=从未记录
    updated_at      TIMESTAMPTZ               --  档案最近改动（画像更新等·改档案≠联系过）
);
CREATE INDEX IF NOT EXISTS idx_customers_type ON customers(customer_type);
CREATE INDEX IF NOT EXISTS idx_customers_tier ON customers(tier);
-- 存量库补列(幂等·时间戳·运行时 shared/customer_touch 也会幂等补)：
ALTER TABLE customers ADD COLUMN IF NOT EXISTS last_contact_at TIMESTAMPTZ;
ALTER TABLE customers ADD COLUMN IF NOT EXISTS updated_at      TIMESTAMPTZ;

--  ===== 3. 价格表（4 级定价）=====
CREATE TABLE IF NOT EXISTS prices (
    price_id        SERIAL PRIMARY KEY,
    product_id      VARCHAR(20) NOT NULL REFERENCES products(product_id),
    factory_price   DECIMAL(10,2),                  --  可空：活动行留空=沿用正常价那一格
    wholesale_price DECIMAL(10,2),                  --  （正常价行三格必填·由写入口保证）
    retail_price    DECIMAL(10,2),
    vip_price       DECIMAL(10,2),
    effective_from  DATE DEFAULT CURRENT_DATE,
    effective_to    DATE,                           --  空=正常价(永不失效)；非空=活动/促销价(有起止)
    effective_to_time TIME,                         --  活动结束日的结束时间（如 20:00·空=整天）
    reminded_at     TIMESTAMPTZ,                    --  「明天结束/明天生效」提醒过一次就记（price_watch）
    voided_at       TIMESTAMPTZ,                    --  非空=已作废(撤回)·取价跳过·不删留痕
    changed_by      VARCHAR(120) DEFAULT '',        --  谁录/谁改
    note            VARCHAR(200) DEFAULT '',        --  「国庆促销」「录错撤回」之类
    import_batch_id INT,                            --  批量导入批次号（撤销按批次打作废标记·价格补充批）
    created_at      TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_prices_product ON prices(product_id);
CREATE INDEX IF NOT EXISTS idx_prices_effective ON prices(product_id, effective_from DESC);
-- 存量库补列(幂等·运行时 db_client.ensure_price_schema 也会幂等补)：
ALTER TABLE prices   ADD COLUMN IF NOT EXISTS import_batch_id INT;
ALTER TABLE products ADD COLUMN IF NOT EXISTS import_batch_id INT;

--  ===== 3b. 价格批量导入批次（预览→提交→可撤销·价格补充）=====
--  撤销=该批 prices 打 voided_at、该批新建 products 标 discontinued，不删任何行。
CREATE TABLE IF NOT EXISTS price_import_batches (
    batch_id          SERIAL PRIMARY KEY,
    enterprise_id     INTEGER,
    filename          VARCHAR(300) DEFAULT '',
    rows              INT DEFAULT 0,                --  预览行数（含跳过）
    inserted_products INT DEFAULT 0,
    inserted_prices   INT DEFAULT 0,
    prices_before     INT DEFAULT 0,                --  提交前本企业有效价格行数快照（撤销核对用）
    created_by        VARCHAR(120) DEFAULT '',
    created_at        TIMESTAMPTZ DEFAULT NOW(),
    undone_at         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_price_import_batches_ent ON price_import_batches(enterprise_id, batch_id DESC);

--  ===== 4. 客户协议价表（VIP 专属价格）=====
CREATE TABLE IF NOT EXISTS customer_agreements (
    agreement_id    SERIAL PRIMARY KEY,
    customer_id     VARCHAR(20) NOT NULL REFERENCES customers(customer_id),
    product_id      VARCHAR(20) NOT NULL REFERENCES products(product_id),
    agreed_price    DECIMAL(10,2) NOT NULL,
    valid_from      DATE DEFAULT CURRENT_DATE,
    valid_until     DATE,
    voided_at       TIMESTAMPTZ,                    --  非空=已作废·取价跳过·不删留痕
    changed_by      VARCHAR(120) DEFAULT '',        --  谁录/谁改
    note            VARCHAR(200) DEFAULT '',
    min_qty         INT,                            --  最小起订量（空=不限·不足起订量退回会员/正常价·价格补充）
    created_at      TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_agreements_customer ON customer_agreements(customer_id);
CREATE INDEX IF NOT EXISTS idx_agreements_product ON customer_agreements(product_id);
-- 存量库补列(幂等·运行时 db_client.ensure_price_schema 也会幂等补)：
ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS min_qty INT;

--  ===== 4b. 阶梯价（价格补充）=====
--  按数量档位给价：qty ≥ min_qty 取满足的最大档；有协议价的客户不看阶梯；受管制品类不许设（对话层拒绝）。
--  一次设整套，旧档打 voided_at 作废不删。
CREATE TABLE IF NOT EXISTS price_tiers (
    tier_id         SERIAL PRIMARY KEY,
    product_id      VARCHAR(20) NOT NULL,
    min_qty         INT NOT NULL,
    price_kind      VARCHAR(12) NOT NULL DEFAULT 'wholesale',  --  wholesale / retail
    price           DECIMAL(10,2) NOT NULL,
    voided_at       TIMESTAMPTZ,
    changed_by      VARCHAR(120) DEFAULT '',
    note            VARCHAR(200) DEFAULT '',
    enterprise_id   INTEGER,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_price_tiers_product ON price_tiers(product_id, price_kind);

--  本地表，与飞书「市场观察台账」字段无关；受管制品类不记不比（对话层拒绝）。
CREATE TABLE IF NOT EXISTS competitor_prices (
    id              SERIAL PRIMARY KEY,
    product_id      VARCHAR(20) NOT NULL,
    competitor      VARCHAR(120) NOT NULL,
    price           DECIMAL(10,2) NOT NULL,
    source          VARCHAR(200) DEFAULT '',
    noted_at        TIMESTAMPTZ DEFAULT NOW(),
    enterprise_id   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_competitor_prices_product ON competitor_prices(product_id, noted_at DESC);

--  ===== 5. 订单表（成交记录）=====
CREATE TABLE IF NOT EXISTS orders (
    order_id        VARCHAR(30) PRIMARY KEY,
    customer_id     VARCHAR(20) NOT NULL REFERENCES customers(customer_id),
    total_amount    DECIMAL(12,2) NOT NULL,
    status          VARCHAR(20) DEFAULT 'pending',
    sales_person    VARCHAR(50),
    order_date      TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_date ON orders(order_date);

--  ===== 6. 知识库（Tier-2 RAG：传一堆资料→反复问）=====
--  向量存 REAL[]（暴力余弦，单企业语料规模够用；上规模再加 pgvector）。
--  运行时 shared/knowledge_base.ensure_kb_schema() 也会幂等建这两张表。
CREATE TABLE IF NOT EXISTS kb_sources (
    source_id    SERIAL PRIMARY KEY,
    chat_id      VARCHAR(80) NOT NULL,
    source_name  VARCHAR(300) NOT NULL,
    kind         VARCHAR(20) DEFAULT 'file',
    uploaded_by  VARCHAR(80) DEFAULT '',
    chunk_count  INT DEFAULT 0,
    sensitivity  VARCHAR(16) DEFAULT 'internal',  --  密级：public/internal/confidential(机密=Agent检索不到)
    superseded_by VARCHAR(300) DEFAULT '',        --  取代链(KB2.0)：被哪篇新资料取代
    superseded_at TIMESTAMPTZ,                    --  非空=在遗忘分区(冷库·检索不命中·可捞回)
    last_hit_at  TIMESTAMPTZ,                     --  时间感(C2)：最近一次被检索命中·NULL=从没人查过
    hit_count    INT DEFAULT 0,                   --  时间感(C2)：累计命中次数
    created_at   TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_kb_sources_chat ON kb_sources(chat_id);

CREATE TABLE IF NOT EXISTS kb_chunks (
    chunk_id     SERIAL PRIMARY KEY,
    source_id    INT NOT NULL,
    chat_id      VARCHAR(80) NOT NULL,
    source_name  VARCHAR(300) NOT NULL,
    chunk_idx    INT NOT NULL,
    text         TEXT NOT NULL,
    sensitivity  VARCHAR(16) DEFAULT 'internal',  --  密级(检索按它过滤机密)
    superseded   BOOLEAN DEFAULT FALSE,           --  取代链：TRUE=遗忘分区,检索永不命中
    embedding    REAL[] NOT NULL,
    created_at   TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_chat ON kb_chunks(chat_id);

--  段落背景（迁移 0034 同 DDL·运行时 shared/kb_contextual.ensure_schema() 也幂等建）：
--  云端 AI 给非机密资料每段写的一句背景（notes·JSON）+ 处理状态；只改向量、kb_chunks.text 原文一个字不动。
CREATE TABLE IF NOT EXISTS kb_contextual (
    chat_id      VARCHAR(80)  NOT NULL,
    source_name  VARCHAR(300) NOT NULL,
    source_id    INTEGER,
    content_hash VARCHAR(64)  NOT NULL DEFAULT '',
    notes        TEXT         NOT NULL DEFAULT '',
    state        VARCHAR(16)  NOT NULL DEFAULT 'waiting',
    applied      BOOLEAN      NOT NULL DEFAULT FALSE,
    embed_model  VARCHAR(120) NOT NULL DEFAULT '',
    gen_version  VARCHAR(16)  NOT NULL DEFAULT '',
    tries        INTEGER      NOT NULL DEFAULT 0,
    next_try_at  TIMESTAMPTZ,
    reason       VARCHAR(40)  NOT NULL DEFAULT '',
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (chat_id, source_name)
);
CREATE INDEX IF NOT EXISTS idx_kb_contextual_applied ON kb_contextual(applied) WHERE applied;

--  知识库音视频的时间索引（迁移 0044 同 DDL·运行时 shared/media_time_index 也幂等建）：讲话分段 + 画面文字按时间，
--  [{s,e,t}]·已过注入中和与价格清洗·资料删除时连带删。
CREATE TABLE IF NOT EXISTS kb_media_index (
    scope        TEXT        NOT NULL,
    source_name  TEXT        NOT NULL,
    kind         TEXT        NOT NULL DEFAULT '',
    duration_s   REAL        NOT NULL DEFAULT 0,
    speech       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    screen       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    body         TEXT        NOT NULL DEFAULT '',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, source_name)
);
CREATE INDEX IF NOT EXISTS idx_kb_media_index_scope ON kb_media_index (scope);

--  识别纠正（迁移 0045 同 DDL·运行时 shared/recognition_corrections 也幂等建）：按企业记住「认错的写法 → 正确写法」。
CREATE TABLE IF NOT EXISTS recognition_corrections (
    enterprise_id  INTEGER     NOT NULL,
    kind           TEXT        NOT NULL,
    key_hash       TEXT        NOT NULL,
    original       TEXT        NOT NULL,
    corrected      TEXT        NOT NULL,
    confirmers     JSONB       NOT NULL DEFAULT '[]'::jsonb,
    by_manager     BOOLEAN     NOT NULL DEFAULT FALSE,
    hits           INTEGER     NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, kind, key_hash)
);
CREATE INDEX IF NOT EXISTS idx_recog_corr_ent ON recognition_corrections (enterprise_id, kind);

--  主题页蒸馏层(KB2.0)：每产品/政策「编译好的一页」；答问先读页、细节查原文
--  页缺/差回退原始检索。内容落库前过合规清洗(受管制品类价格→抹成合规占位)。
--  运行时 shared/topic_pages._ensure_schema() 幂等建表。
CREATE TABLE IF NOT EXISTS kb_topic_pages (
    page_id      SERIAL PRIMARY KEY,
    chat_id      VARCHAR(120) NOT NULL,
    topic        VARCHAR(200) NOT NULL,
    content      TEXT NOT NULL,
    source_names TEXT DEFAULT '',
    quality      VARCHAR(12) DEFAULT 'ok',   --  ok/poor(poor=读路径跳过→回退原始检索)
    updated_at   TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(chat_id, topic)
);
CREATE INDEX IF NOT EXISTS idx_topic_pages_chat ON kb_topic_pages(chat_id);

--  企业登记：每家企业一行，老板注册即建一家；
--  系统发一个企业邀请码(invite_code)；老板把码发给员工，员工凭码注册即自动归入本企业。
--  产品是「单企业私有实例」（单实例时只有一家）。
--  plan=订阅档、status=active/suspended（服务状态）。
CREATE TABLE IF NOT EXISTS enterprises (
    enterprise_id  SERIAL PRIMARY KEY,
    name           VARCHAR(120) NOT NULL,
    invite_code    VARCHAR(24) UNIQUE NOT NULL,
    boss_user_id   INTEGER,
    plan           VARCHAR(20) DEFAULT 'trial',
    status         VARCHAR(20) DEFAULT 'active',
    paid_until     DATE,                      --  服务有效期至：空=未生效；<今=已到期
    industry       VARCHAR(40) DEFAULT '通用',  --  行业标签(上传知识库后自动识别；默认通用·非特定行业)
    points_balance      BIGINT DEFAULT 0,     --  积分余额：可为负=缓冲期欠账，充值后抵扣
    points_grace_until  TIMESTAMPTZ,          --  积分耗尽缓冲到点(余额首次≤0 时置 now+4h)；<now 且余额≤0=硬停
    model               VARCHAR(40),          --  服务配置标识(总部分配)；空=默认
    concierge_activated BOOLEAN DEFAULT FALSE,  --  已停用(对外客服对所有企业开放·按积分扣·老列保留不删)
    created_at     TIMESTAMPTZ DEFAULT NOW()
);



--  本实例专属密钥（随镜像不带·每家不同）。id_pepper=身份证哈希盐（PIPL 防离线爆破，
--  首次注册时自动生成随机值，之后恒定）。运行时也会幂等建它。
CREATE TABLE IF NOT EXISTS instance_secrets (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);



--  积分流水：充值(+)/扣减(-)/CDK 发放(+) 留痕，对账与展示用。正交合规红线：只数字。
CREATE TABLE IF NOT EXISTS points_ledger (
    id             SERIAL PRIMARY KEY,
    enterprise_id  INTEGER NOT NULL,
    delta          BIGINT NOT NULL,           --  +充值/发放，-扣减
    reason         VARCHAR(40) NOT NULL,      --  cdk_grant / recharge / usage_deduct
    balance_after  BIGINT NOT NULL,
    ts             TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_points_ledger_ent ON points_ledger(enterprise_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_enterprises_invite ON enterprises(invite_code);

--  用量台账：按天/成员/AI 同事聚合的用量计数（员工效能面板数据源）。
--  按 operator(飞书 open_id) 落，查询时 JOIN app_users(feishu_open_id)→enterprise_id。
--  instance_id：多实例场景标识（本地='local'）。
--  正交合规红线：只存用量数字（token/次数），绝无价格/聊天原文。
CREATE TABLE IF NOT EXISTS vendor_usage (
    day               DATE NOT NULL,
    instance_id       VARCHAR(64) NOT NULL DEFAULT 'local',
    operator          VARCHAR(128) NOT NULL DEFAULT '',
    agent             VARCHAR(32) NOT NULL DEFAULT '',
    calls             INTEGER NOT NULL DEFAULT 0,
    model             VARCHAR(32) NOT NULL DEFAULT '',  --  统计口径标识(聚合用)
    in_tokens         BIGINT NOT NULL DEFAULT 0,
    out_tokens        BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens BIGINT NOT NULL DEFAULT 0,
    cache_write_tokens BIGINT NOT NULL DEFAULT 0,  --  缓存写入 token 计数
    points            BIGINT NOT NULL DEFAULT 0,   --  用量积分计数
    cost_micro_usd    BIGINT NOT NULL DEFAULT 0,   --  内部对账字段(微单位)
    enterprise_id     INTEGER,                     --  行上自带的归属企业(算力行·无 operator 时按企业拆账用；NULL=仍按 operator 归)
    PRIMARY KEY (day, instance_id, operator, agent, model)
);
CREATE INDEX IF NOT EXISTS idx_vendor_usage_day ON vendor_usage(day);

--  用量分析·脱敏信号归集。只存**去标识聚合元数据**（意图大类/agent/工具/质量档
--  + 合规·风控触发计数），绝无聊天原文/PII/价格。
--  本进程缓冲 → flush 聚合落这里。
CREATE TABLE IF NOT EXISTS flywheel_signals (
    day            DATE NOT NULL,
    instance_id    VARCHAR(64) NOT NULL DEFAULT 'local',
    intent         VARCHAR(24) NOT NULL DEFAULT 'other',   --  意图大类(固定枚举·非原文)
    agent          VARCHAR(24) NOT NULL DEFAULT 'unknown',
    tool           VARCHAR(40) NOT NULL DEFAULT '',
    quality        VARCHAR(16) NOT NULL DEFAULT 'ok',       --  ok/retry/empty/error/blocked
    count          BIGINT NOT NULL DEFAULT 0,
    redline_blocks BIGINT NOT NULL DEFAULT 0,               --  合规红线触发计数(纯数字)
    risk_blocks    BIGINT NOT NULL DEFAULT 0,               --  风控拦截计数
    PRIMARY KEY (day, instance_id, intent, agent, tool, quality)
);
CREATE INDEX IF NOT EXISTS idx_flywheel_day ON flywheel_signals(day);

--  用量分析·质量样本（严格受控·可整体关闭）。只采集**失败案例**（error/empty/blocked/retry），
--  文本先经去标识处理（手机/身份证/邮箱/账号/一切价格金额/主体名 全部抹除）后才入库；
--  无 operator/无 PII；绝不留价（合规正交）。
CREATE TABLE IF NOT EXISTS flywheel_samples (
    id            BIGSERIAL PRIMARY KEY,
    day           DATE NOT NULL DEFAULT CURRENT_DATE,
    instance_id   VARCHAR(64) NOT NULL DEFAULT 'local',
    intent        VARCHAR(24) NOT NULL DEFAULT 'other',
    agent         VARCHAR(24) NOT NULL DEFAULT 'unknown',
    tool          VARCHAR(40) NOT NULL DEFAULT '',
    quality       VARCHAR(16) NOT NULL DEFAULT 'error',
    redacted_text TEXT NOT NULL DEFAULT '',     --  已去标识·绝无原始 PII/价格
    reviewed      BOOLEAN NOT NULL DEFAULT FALSE,
    note          TEXT NOT NULL DEFAULT '',     --  人工评审备注 → 改进 backlog
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_flywheel_samples_created ON flywheel_samples(created_at);

--  产品改进事项：改进项从提出到上线的状态流转。纯产品改进元数据·无 PII。
CREATE TABLE IF NOT EXISTS evolution_items (
    id         BIGSERIAL PRIMARY KEY,
    title      VARCHAR(200) NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    source     VARCHAR(16) NOT NULL DEFAULT 'manual',   --  failure/sample/manual
    status     VARCHAR(16) NOT NULL DEFAULT 'idea',      --  idea/planned/building/shipped
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    shipped_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_evolution_status ON evolution_items(status);

--  后台真鉴权：系统登录账号。account=手机号或邮箱(唯一)；
--  密码 scrypt 派生(自带盐)。role 与 RBAC 同口径(boss/manager/sales/ops/default/vendor)；
--  feishu_open_id 绑定后 Web 身份↔bot↔RBAC 三合一。
--  status: pending(待老板审批分配角色) / active / disabled；verified=手机或邮箱是否已验证(真实注册)。
--  enterprise_id=所属企业；position=职位；身份证按 PIPL 合规处理——只存脱敏(id_card_masked)
--  与加盐哈希(id_card_hash，去重/将来实名核验用)，绝不存明文。
CREATE TABLE IF NOT EXISTS app_users (
    user_id        SERIAL PRIMARY KEY,
    account        VARCHAR(120) UNIQUE NOT NULL,
    account_type   VARCHAR(10) DEFAULT 'phone',
    password_hash  VARCHAR(255) NOT NULL,
    role           VARCHAR(20) DEFAULT 'default',
    name           VARCHAR(80) DEFAULT '',
    feishu_open_id VARCHAR(120) DEFAULT '',
    wecom_userid   VARCHAR(120) DEFAULT '',
    enterprise_id  INTEGER,
    position       VARCHAR(80) DEFAULT '',
    id_card_masked VARCHAR(40) DEFAULT '',
    id_card_hash   VARCHAR(128) DEFAULT '',
    status         VARCHAR(20) DEFAULT 'active',
    verified       BOOLEAN DEFAULT FALSE,
    created_at     TIMESTAMPTZ DEFAULT NOW(),
    last_login_at  TIMESTAMPTZ,                 --  最后一次登录成功(网页/桌面)·NULL=本功能上线后没登过
    idle_notified_at TIMESTAMPTZ                --  闲置提醒上次通知老板的时间(30 天内不重复)
);
CREATE INDEX IF NOT EXISTS idx_app_users_account ON app_users(account);
CREATE INDEX IF NOT EXISTS idx_app_users_enterprise ON app_users(enterprise_id);
-- 存量库补列(幂等·时间戳·运行时 shared/account_watch 也会幂等补)：
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS last_login_at    TIMESTAMPTZ;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS idle_notified_at TIMESTAMPTZ;
-- 海外 IM 通道绑定列(员工在该通道发「绑定 <认领码>」写入·一个平台身份只认一个账号)：
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS whatsapp_id     VARCHAR(120) DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS telegram_id     VARCHAR(120) DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS messenger_psid  VARCHAR(120) DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS instagram_igsid VARCHAR(120) DEFAULT '';
-- 飞书 union_id（同一企业的自建应用之间相同·事件自带·不调通讯录）：六个机器人收到的 open_id 各不相同，
-- 按它换回账号表里那个 open_id（运行时 main._canonical_open_id 也幂等补列并回填）：
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS feishu_union_id VARCHAR(120) DEFAULT '';
-- 各通道绑定时间(WhatsApp 身份=手机号·满期限要本人重新确认·换号即解除；运行时 channels/bindings 也幂等补)：
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS whatsapp_bound_at  TIMESTAMPTZ;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS telegram_bound_at  TIMESTAMPTZ;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS messenger_bound_at TIMESTAMPTZ;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS instagram_bound_at TIMESTAMPTZ;
-- 个人资料 + 账户安全(迁移 0016·运行时 shared/user_profile 与 shared/account_security 也幂等补)：
-- job_role=展示用职务标签(与 RBAC 角色 role 无关·改它不改权限)；personal_instructions=个人数据(不进日志/匿名统计)。
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS display_name          VARCHAR(80)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS preferred_name        VARCHAR(60)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS job_role              VARCHAR(24)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS avatar_key            VARCHAR(80)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS personal_instructions TEXT         DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS profile_updated_at    TIMESTAMPTZ;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS require_trusted_device BOOLEAN     DEFAULT FALSE;
CREATE TABLE IF NOT EXISTS user_avatars (
    user_id       INTEGER PRIMARY KEY,
    enterprise_id INTEGER,
    mime          VARCHAR(20) NOT NULL DEFAULT 'image/webp',
    data          BYTEA NOT NULL,
    still         BYTEA,
    animated      BOOLEAN NOT NULL DEFAULT FALSE,
    version       VARCHAR(24) NOT NULL DEFAULT '',
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS user_devices (
    id            BIGSERIAL PRIMARY KEY,
    user_id       INTEGER NOT NULL,
    enterprise_id INTEGER,
    device_hash   VARCHAR(64) NOT NULL,
    client        VARCHAR(16) NOT NULL DEFAULT 'browser',
    label         VARCHAR(80) NOT NULL DEFAULT '',
    platform      VARCHAR(40) NOT NULL DEFAULT '',
    trusted       BOOLEAN NOT NULL DEFAULT FALSE,
    trusted_at    TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, device_hash)
);
CREATE INDEX IF NOT EXISTS idx_user_devices_user ON user_devices(user_id);
-- 二次验证(迁移 0023·运行时 shared/second_factor.ensure_tables 也幂等建)：一人一行。
-- secret_enc=验证器密钥(field_crypto 加密·CONVO_ENC_KEY·没钥匙拒开)；enabled=输入一次验证码确认后才 TRUE；
-- pending_*=「开始设置」后待确认的密钥(15 分钟)；recovery_hashes=8 个一次性恢复码的 sha256 清单(JSON·码本身绝不落库)；
-- last_step=最近一次验过的 30 秒步号(防重放)。错次锁定在 Redis，不进库。
CREATE TABLE IF NOT EXISTS user_second_factor (
    user_id            INTEGER PRIMARY KEY,
    enterprise_id      INTEGER,
    secret_enc         TEXT        NOT NULL DEFAULT '',
    enabled            BOOLEAN     NOT NULL DEFAULT FALSE,
    pending_secret_enc TEXT        NOT NULL DEFAULT '',
    pending_at         TIMESTAMPTZ,
    confirmed_at       TIMESTAMPTZ,
    recovery_hashes    TEXT        NOT NULL DEFAULT '[]',
    last_step          BIGINT      NOT NULL DEFAULT 0,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

--  团队资产沉淀：团队用 AI 产出的好东西(报价/方案模板
--  推广话术、SOP、经营口径…)存下来、全团队共享、越攒越多；Agent 可直接检索复用。
--  合规正交(只存团队自写文本，不经价格链路)。判重键=(归属,类型,标题)，见下方唯一索引。
CREATE TABLE IF NOT EXISTS team_assets (
    id          SERIAL PRIMARY KEY,
    kind        VARCHAR(40)  NOT NULL DEFAULT '模板',
    title       VARCHAR(200) NOT NULL,
    content     TEXT         NOT NULL DEFAULT '',
    tags        TEXT         NOT NULL DEFAULT '',
    created_by  VARCHAR(80)  NOT NULL DEFAULT '',
    use_count   INTEGER      NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    enterprise_id INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_team_assets_ent_kind_title
    ON team_assets (COALESCE(enterprise_id, 0), kind, title);

--  增值功能"双审批 + 付款门 + 一键更新"：evolution_items 状态 'published'=已上架(第1道)；
--  本表记录每家客户老板「一键更新」应用了哪个进化项(第2道·客户批)。
--  闸：apply 必须 item.status='published' 且 企业服务有效(paid_until)。幂等(主键防重复应用)。
CREATE TABLE IF NOT EXISTS enterprise_evolutions (
    enterprise_id INTEGER     NOT NULL,
    item_id       BIGINT      NOT NULL,
    applied_by    VARCHAR(80) NOT NULL DEFAULT '',
    applied_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (enterprise_id, item_id)
);

--  会话历史库 L1（永久底账，与 db/migrations/0001 同 DDL；fresh install 由此建
--  既有库由 migrate 应用 0001）。内容列 content_enc = field_crypto 加密密文。详见 conversation_store.py。
CREATE TABLE IF NOT EXISTS conversations (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    chat_id       TEXT NOT NULL,
    agent         TEXT NOT NULL,
    operator      TEXT,
    title         TEXT,
    msg_count     INTEGER NOT NULL DEFAULT 0,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_conv_lookup ON conversations(chat_id, agent, last_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_ent    ON conversations(enterprise_id, last_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_op     ON conversations(operator, last_at DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL,
    content_enc     TEXT NOT NULL,
    operator        TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON chat_messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS enterprise_settings (
    enterprise_id        INTEGER PRIMARY KEY,
    convo_retention_days INTEGER NOT NULL DEFAULT 0,
    history_visibility   TEXT    NOT NULL DEFAULT 'role',
    archive_after_days   INTEGER NOT NULL DEFAULT 90,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

--  长期摘要记忆 L6（迁移 0002 同 DDL）：老板一键「整理记忆」归纳旧对话，原文保留(digested_at 仅标记)。
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS digested_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS conversation_digests (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    summary_enc   TEXT NOT NULL,
    conv_count    INTEGER NOT NULL DEFAULT 0,
    covered_from  TIMESTAMPTZ,
    covered_to    TIMESTAMPTZ,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_digest_ent ON conversation_digests(enterprise_id, created_at DESC);

--  经验沉淀引擎（迁移 0003 同 DDL）：成交/流失记录→AI洞察报告→确认沉淀。报告加密(含客户语言)。
CREATE TABLE IF NOT EXISTS experience_reports (
    id             BIGSERIAL PRIMARY KEY,
    enterprise_id  INTEGER,
    title          TEXT,
    won_count      INTEGER NOT NULL DEFAULT 0,
    lost_count     INTEGER NOT NULL DEFAULT 0,
    report_enc     TEXT NOT NULL,
    items_enc      TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'draft',
    kb_source_name TEXT,
    created_by     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_exp_ent ON experience_reports(enterprise_id, created_at DESC);

--  建库向导（迁移 0004 同 DDL）：喂资料→AI 分类+抽FAQ+标密级→确认入库。提案加密(含文档正文)。
CREATE TABLE IF NOT EXISTS kb_intake_jobs (
    id             BIGSERIAL PRIMARY KEY,
    enterprise_id  INTEGER,
    status         TEXT NOT NULL DEFAULT 'draft',
    doc_count      INTEGER NOT NULL DEFAULT 0,
    proposals_enc  TEXT NOT NULL,
    ingested_count INTEGER NOT NULL DEFAULT 0,
    created_by     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    done_at        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_kbjob_ent ON kb_intake_jobs(enterprise_id, created_at DESC);

--  知识库自测（迁移 0006 同 DDL）：每企业按自己资料出题自测的分数。
CREATE TABLE IF NOT EXISTS kb_self_tests (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    scope         TEXT NOT NULL DEFAULT '',
    n_questions   INTEGER NOT NULL DEFAULT 0,
    top_k         INTEGER NOT NULL DEFAULT 3,
    recall        REAL NOT NULL DEFAULT 0,
    mrr           REAL NOT NULL DEFAULT 0,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_kbselftest_ent ON kb_self_tests(enterprise_id, created_at DESC);

--  ===== 操作留痕 =====
--  这两张表原来只在运行时首次写留痕时自动创建，本文件里没有 → 全新装机在「首条留痕落库
--  之前」的窗口期内，直读它们做统计的页面会取数失败。此处随建库一并预建：一处覆盖所有
--  读取方。DDL 与运行时自动建表逐字同源、两边幂等互不冲突（改一边要同步改另一边）。
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id  SERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ DEFAULT NOW(),
    trace_id  VARCHAR(40) DEFAULT '',
    event     VARCHAR(60) NOT NULL,
    fields    JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_audit_log_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_audit_log_event ON audit_log(event);
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS chain_hash VARCHAR(64) NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS audit_chain_head (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    last_hash  VARCHAR(64) NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
INSERT INTO audit_chain_head(id, last_hash) VALUES (1, '') ON CONFLICT DO NOTHING;

--  员工行为看板的「已核实」记录（与运行时自动建表同源·同理由随建库预建）
CREATE TABLE IF NOT EXISTS monitor_acks (
    ack_id    SERIAL PRIMARY KEY,
    operator  VARCHAR(64) NOT NULL,
    event     VARCHAR(60) NOT NULL,
    acked_at  TIMESTAMPTZ DEFAULT NOW(),
    acked_by  VARCHAR(64) DEFAULT '',
    note      TEXT DEFAULT '',
    enterprise_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_monitor_acks_oe ON monitor_acks(operator, event);
ALTER TABLE monitor_acks ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;

--  内容中心草稿库（迁移 0017 同 DDL·运行时 shared/content_store.ensure_table 也幂等建）：
--  要对外发布的图文帖/短视频。eid 必填（单租户也写）·所有读写按 eid 过滤；媒体文件在持久卷不进库。
CREATE TABLE IF NOT EXISTS content_drafts (
    id              BIGSERIAL PRIMARY KEY,
    eid             INTEGER NOT NULL,
    created_by      TEXT NOT NULL DEFAULT '',
    created_by_name TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'post' CHECK (kind IN ('post', 'video')),
    title           TEXT NOT NULL DEFAULT '',
    body            TEXT NOT NULL DEFAULT '',
    hashtags        TEXT[] NOT NULL DEFAULT '{}',
    lang            TEXT NOT NULL DEFAULT 'zh',
    channels        TEXT[] NOT NULL DEFAULT '{}',
    media           JSONB NOT NULL DEFAULT '[]'::jsonb,
    video           JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'draft',
    guard           JSONB,
    approval_id     BIGINT,
    content_hash    TEXT,
    scheduled_at    TIMESTAMPTZ,
    results         JSONB NOT NULL DEFAULT '{}'::jsonb,
    platform_opts   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
--  （迁移 0018）：各平台专属发布选项（TikTok 可见范围/互动/商业披露/AI 标注）·进内容指纹·旧库幂等补列
ALTER TABLE content_drafts ADD COLUMN IF NOT EXISTS platform_opts JSONB NOT NULL DEFAULT '{}'::jsonb;
CREATE INDEX IF NOT EXISTS idx_content_drafts_eid_status ON content_drafts(eid, status);
CREATE INDEX IF NOT EXISTS idx_content_drafts_eid_updated ON content_drafts(eid, updated_at DESC);

--  素材自动识别的人工点选 + 同机型同设置记忆（迁移 0019 同 DDL·运行时 shared/media_library.ensure_table 也幂等建）：
--  scope=file 一个素材的人工选择（key=草稿号:素材号）；scope=preset 企业级记忆（key=识别签名）。识别结果本身在素材条目里。
CREATE TABLE IF NOT EXISTS media_probe_choices (
    eid             INTEGER NOT NULL,
    scope           TEXT NOT NULL CHECK (scope IN ('file', 'preset')),
    key             TEXT NOT NULL,
    choice          JSONB NOT NULL DEFAULT '{}'::jsonb,
    label           TEXT NOT NULL DEFAULT '',
    set_by          TEXT NOT NULL DEFAULT '',
    set_by_name     TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, scope, key)
);

--  素材整理 P1 + P2（迁移 0020 同 DDL·运行时 shared/media_organize.ensure_table 也幂等建）：整理结果在素材条目的 sift 里；
--  media_transcripts=讲话转写全文（按段带时间点·按文件指纹对得上才用）；media_sift_marks=人的判断（不是废片 / 保留这个 / 不是重复）。
CREATE TABLE IF NOT EXISTS media_transcripts (
    eid             INTEGER NOT NULL,
    draft_id        BIGINT NOT NULL,
    media_id        TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    lang            TEXT NOT NULL DEFAULT '',
    segs            JSONB NOT NULL DEFAULT '[]'::jsonb,
    body            TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, draft_id, media_id)
);
CREATE TABLE IF NOT EXISTS media_sift_marks (
    eid             INTEGER NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('waste', 'dup')),
    key             TEXT NOT NULL,
    sha256          TEXT NOT NULL DEFAULT '',
    value           TEXT NOT NULL DEFAULT '',
    set_by          TEXT NOT NULL DEFAULT '',
    set_by_name     TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, kind, key)
);

--  本机出片（迁移 0021 同 DDL·运行时 shared/local_render._PgBackend 也幂等建）：员工电脑上的应用端登记（一台电脑一行）。
--  派单状态写在 content_drafts.video.render（where / agent / job / 租约）；key_hash=电脑密钥的 sha256（密钥只在登记时返回一次）。
CREATE TABLE IF NOT EXISTS render_agents (
    agent_id        TEXT PRIMARY KEY,
    eid             INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    info            JSONB NOT NULL DEFAULT '{}'::jsonb,
    state           JSONB NOT NULL DEFAULT '{}'::jsonb,
    key_hash        TEXT NOT NULL,
    seen_at         DOUBLE PRECISION NOT NULL DEFAULT 0,
    revoked         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_render_agents_eid_seen ON render_agents(eid, seen_at DESC);

--  对话中枢上传原件加密留存 7 天（迁移 0026 同 DDL·运行时 shared/upload_vault 也幂等建）：只有登记信息，文件加密存在 main 的独立卷。
--  name_enc=原文件名（AES-GCM 加密）；sha256_keyed=带钥匙的内容校验值；key_fp=存时钥匙指纹；删除时文件名与校验值一并清空。
CREATE TABLE IF NOT EXISTS chat_upload_vault (
    vault_id        TEXT PRIMARY KEY,
    enterprise_id   INTEGER,
    owner_uid       INTEGER NOT NULL,
    conv_id         TEXT NOT NULL DEFAULT '',
    name_enc        TEXT NOT NULL DEFAULT '',
    mime            TEXT NOT NULL DEFAULT '',
    size_bytes      BIGINT NOT NULL DEFAULT 0,
    sha256_keyed    TEXT NOT NULL DEFAULT '',
    key_fp          TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL,
    deleted_at      TIMESTAMPTZ,
    delete_reason   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_owner ON chat_upload_vault(owner_uid, created_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_ent ON chat_upload_vault(enterprise_id, created_at) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_exp ON chat_upload_vault(expires_at) WHERE deleted_at IS NULL;
--  迁移 0029：区分上传原件（upload·原有行）/ 同事生成的文件（output·默认留 90 天·跟对话一起删）
ALTER TABLE chat_upload_vault ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'upload';

--  对话中枢·对话连续性（迁移 0027 同 DDL·运行时 shared/hub_transcript 也幂等建）：一个对话一份完整记录（不分同事·不过期）。
--  kind=turn 每轮一行（用户原话+文件文字 / 最终回复 / 应答同事 / 本轮文件·内容与文件名加密）；kind=summary 前情摘要（covers_upto=覆盖到的行）。
CREATE TABLE IF NOT EXISTS hub_transcript (
    id              BIGSERIAL PRIMARY KEY,
    enterprise_id   INTEGER NOT NULL,
    user_id         BIGINT NOT NULL,
    conv_id         TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'turn' CHECK (kind IN ('turn', 'summary')),
    user_enc        TEXT NOT NULL DEFAULT '',
    reply_enc       TEXT NOT NULL DEFAULT '',
    speakers        TEXT NOT NULL DEFAULT '',
    files_enc       TEXT NOT NULL DEFAULT '',
    covers_upto     BIGINT,
    chars           INTEGER NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_hub_transcript_conv ON hub_transcript(enterprise_id, user_id, conv_id, id);
CREATE INDEX IF NOT EXISTS idx_hub_transcript_ent_time ON hub_transcript(enterprise_id, created_at);
CREATE INDEX IF NOT EXISTS idx_hub_transcript_user ON hub_transcript(user_id);
--  删掉的会话号永久记录（迁移 0027 同 DDL）：前端墓碑会过期，这里不过期；删除时刻之前的记录一律不读；删账户连带删。
CREATE TABLE IF NOT EXISTS hub_conv_deleted (
    enterprise_id   INTEGER NOT NULL,
    user_id         BIGINT NOT NULL,
    conv_id         TEXT NOT NULL,
    deleted_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, conv_id)
);
--  计算沙箱运行记录（迁移 0028 同 DDL·运行时 shared/compute_runs 也幂等建）：每次运行一行·程序原文加密留 30 天·按企业隔离。
CREATE TABLE IF NOT EXISTS compute_runs (
    run_id           TEXT        PRIMARY KEY,
    enterprise_id    INTEGER,
    user_id          BIGINT      NOT NULL,
    agent            TEXT        NOT NULL DEFAULT '',
    conv_hash        TEXT        NOT NULL DEFAULT '',
    status           TEXT        NOT NULL DEFAULT '',
    purpose_enc      TEXT        NOT NULL DEFAULT '',
    code_enc         TEXT        NOT NULL DEFAULT '',
    code_sha256      TEXT        NOT NULL DEFAULT '',
    code_len         INTEGER     NOT NULL DEFAULT 0,
    inputs           JSONB       NOT NULL DEFAULT '[]'::jsonb,
    outputs          JSONB       NOT NULL DEFAULT '{}'::jsonb,
    static_hits      JSONB       NOT NULL DEFAULT '[]'::jsonb,
    rx_context       BOOLEAN     NOT NULL DEFAULT FALSE,
    names_available  BOOLEAN     NOT NULL DEFAULT TRUE,
    rc               INTEGER,
    timed_out        BOOLEAN     NOT NULL DEFAULT FALSE,
    wall_ms          INTEGER     NOT NULL DEFAULT 0,
    cpu_ms           INTEGER     NOT NULL DEFAULT 0,
    maxrss_mb        INTEGER     NOT NULL DEFAULT 0,
    leftover_killed  INTEGER     NOT NULL DEFAULT 0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at       TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_compute_runs_ent ON compute_runs(enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_compute_runs_user ON compute_runs(user_id);
CREATE INDEX IF NOT EXISTS idx_compute_runs_exp ON compute_runs(expires_at);
--  组织架构·（迁移 0030 同 DDL·运行时 shared/org 也幂等建）：多级部门 + 直属上级 + 表格导入批次。只是数据，不改任何判定·按企业隔离·不存手机邮箱明文。
CREATE TABLE IF NOT EXISTS org_departments (
    dept_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    name VARCHAR(80) NOT NULL,
    parent_id BIGINT REFERENCES org_departments(dept_id),
    head_person_id BIGINT,
    sort_no INTEGER NOT NULL DEFAULT 0,
    source VARCHAR(12) NOT NULL DEFAULT 'manual',
    ext_path TEXT NOT NULL DEFAULT '',
    archived_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_org_dept_name
    ON org_departments (enterprise_id, COALESCE(parent_id, 0), name) WHERE archived_at IS NULL;
CREATE TABLE IF NOT EXISTS org_people (
    person_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    user_id BIGINT,
    display_name VARCHAR(80) NOT NULL DEFAULT '',
    dept_id BIGINT REFERENCES org_departments(dept_id),
    extra_dept_ids BIGINT[] NOT NULL DEFAULT '{}',
    manager_person_id BIGINT REFERENCES org_people(person_id),
    dotted_person_id BIGINT REFERENCES org_people(person_id),
    title VARCHAR(80) NOT NULL DEFAULT '',
    status VARCHAR(8) NOT NULL DEFAULT 'active',
    left_at TIMESTAMPTZ,
    ext_platform VARCHAR(12) NOT NULL DEFAULT '',
    ext_key_hash VARCHAR(64) NOT NULL DEFAULT '',
    match_hashes TEXT[] NOT NULL DEFAULT '{}',
    source VARCHAR(12) NOT NULL DEFAULT 'manual',
    updated_by VARCHAR(80) NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_org_people_user
    ON org_people (enterprise_id, user_id) WHERE user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_org_people_mgr ON org_people (enterprise_id, manager_person_id);
CREATE INDEX IF NOT EXISTS idx_org_people_dept ON org_people (enterprise_id, dept_id);
CREATE TABLE IF NOT EXISTS org_settings (
    enterprise_id INTEGER PRIMARY KEY,
    route_mode VARCHAR(10) NOT NULL DEFAULT 'stepwise',
    step_timeout_h INTEGER NOT NULL DEFAULT 48,
    self_quota_autopass BOOLEAN NOT NULL DEFAULT FALSE,
    superiors_can_grant BOOLEAN NOT NULL DEFAULT FALSE,
    superiors_can_delegate BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by VARCHAR(80) NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS org_import_batches (
    batch_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    platform VARCHAR(12) NOT NULL,
    filename_enc TEXT NOT NULL DEFAULT '',
    file_sha256 VARCHAR(64) NOT NULL,
    column_map JSONB NOT NULL,
    preview_enc TEXT NOT NULL DEFAULT '',
    summary JSONB NOT NULL DEFAULT '{}',
    before_enc TEXT NOT NULL DEFAULT '',
    status VARCHAR(10) NOT NULL DEFAULT 'preview',
    created_by_uid BIGINT,
    applied_by_uid BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    applied_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_org_import_ent ON org_import_batches (enterprise_id, batch_id DESC);
CREATE INDEX IF NOT EXISTS idx_org_import_sha ON org_import_batches (enterprise_id, file_sha256);
CREATE TABLE IF NOT EXISTS org_import_templates (
    enterprise_id INTEGER NOT NULL,
    platform VARCHAR(12) NOT NULL,
    column_map JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, platform)
);
--  同事性格养成（迁移 0031 同 DDL·运行时 shared/colleague_habits 也幂等建）：一行一条相处习惯·按企业隔离·owner_key NULL=公司级。
--  status candidate/trial/active/archived；source explicit/implicit/boss；evidence 只存短线索和时间；删账户时个人级硬删。
CREATE TABLE IF NOT EXISTS colleague_habits (
    id              BIGSERIAL   PRIMARY KEY,
    enterprise_id   INTEGER,
    agent           VARCHAR(32) NOT NULL,
    owner_key       VARCHAR(96),
    category        VARCHAR(16) NOT NULL,
    habit_key       VARCHAR(64) NOT NULL,
    text            TEXT        NOT NULL,
    status          VARCHAR(12) NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','trial','active','archived')),
    source          VARCHAR(12) NOT NULL DEFAULT 'explicit' CHECK (source IN ('explicit','implicit','boss')),
    explicit_count  INTEGER     NOT NULL DEFAULT 0,
    streak          INTEGER     NOT NULL DEFAULT 0,
    evidence_count  INTEGER     NOT NULL DEFAULT 0,
    evidence        TEXT        NOT NULL DEFAULT '[]',
    locked          BOOLEAN     NOT NULL DEFAULT FALSE,
    created_by      VARCHAR(80) NOT NULL DEFAULT '',
    first_seen      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen       TIMESTAMPTZ NOT NULL DEFAULT now(),
    trial_since     TIMESTAMPTZ,
    archived_at     TIMESTAMPTZ,
    archive_reason  VARCHAR(16) NOT NULL DEFAULT '',
    replaced_by     BIGINT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_colleague_habits_bucket ON colleague_habits(enterprise_id, agent, owner_key, status);
CREATE INDEX IF NOT EXISTS idx_colleague_habits_owner ON colleague_habits(owner_key) WHERE owner_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_colleague_habits_live ON colleague_habits(COALESCE(enterprise_id, -1), agent, COALESCE(owner_key, ''), habit_key) WHERE status <> 'archived';
--  第一次用时那句告知提示过没有（记在本人账号上·提示过不再弹·删账户连带删）。
CREATE TABLE IF NOT EXISTS colleague_habits_notice (
    user_id         INTEGER     PRIMARY KEY,
    enterprise_id   INTEGER,
    seen_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ========== 审批单 + 审批按上级逐级走（组织架构·迁移 0032·shared/approval_gate._SCHEMA_SQL 同一份）==========
--  approval_requests 原来只由代码自愈建表；这里补进全新装机基线（与迁移 0032 逐句相同·锁 test_approval_chain_1112）。
--  route_mode=legacy 只老板批 / chain 按上级逐级；assignee_uid=当前这一级该谁批（空=老板层）；approval_steps 每一级一行。
CREATE TABLE IF NOT EXISTS approval_requests (
    ticket_id   SERIAL PRIMARY KEY,
    chat_id     VARCHAR(80) DEFAULT '',
    agent       VARCHAR(20) NOT NULL,
    task_text   TEXT NOT NULL,
    reason      VARCHAR(200) NOT NULL,
    status      VARCHAR(10) DEFAULT 'PENDING',
    requester   VARCHAR(120) DEFAULT '',
    decided_by  VARCHAR(80) DEFAULT '',
    comment     VARCHAR(500) DEFAULT '',
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    decided_at  TIMESTAMPTZ,
    reminded_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_approval_status ON approval_requests(status);
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS requester VARCHAR(120) DEFAULT '';
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS enterprise_id BIGINT;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMPTZ;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS payload JSONB;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS is_test BOOLEAN DEFAULT FALSE;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS requester_uid BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_approval_pending
ON approval_requests(chat_id, md5(task_text)) WHERE status='PENDING';
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS route_mode VARCHAR(10) DEFAULT 'legacy';
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS assignee_uid BIGINT;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS measure JSONB;
CREATE INDEX IF NOT EXISTS idx_approval_assignee ON approval_requests (enterprise_id, assignee_uid) WHERE status = 'PENDING';
CREATE TABLE IF NOT EXISTS approval_steps ( ticket_id INTEGER NOT NULL REFERENCES approval_requests(ticket_id), step_no SMALLINT NOT NULL, approver_uid BIGINT, acting_uid BIGINT, delegation_id BIGINT, power JSONB, decision VARCHAR(12) NOT NULL DEFAULT 'pending', comment VARCHAR(500) NOT NULL DEFAULT '', started_at TIMESTAMPTZ, reminded_at TIMESTAMPTZ, decided_at TIMESTAMPTZ, PRIMARY KEY (ticket_id, step_no));
CREATE INDEX IF NOT EXISTS idx_approval_steps_pending ON approval_steps (ticket_id) WHERE decision = 'pending';

-- ========== 额度（组织架构·迁移 0033·shared/quota_policy._DDL 同一份）==========
--  某人或某角色某一项能做多大：subject = role:* / user:*；item_key = 单笔成交金额 / 让价幅度 / 改正常价幅度 / 客情单笔；
--  granted_by_uid 空 = 老板设的。没有任何一行 = 全部按原来的规则走。
CREATE TABLE IF NOT EXISTS quota_policy (
    enterprise_id INTEGER NOT NULL,
    subject TEXT NOT NULL,
    item_key VARCHAR(32) NOT NULL,
    limit_value NUMERIC(14,4) NOT NULL,
    granted_by_uid BIGINT,
    updated_by VARCHAR(80) NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, subject, item_key)
);

-- ========== 代批 / 临时破例 / 管理员（组织架构·迁移 0035·capability_policy._DDL + org_grants._DDL 同一份）==========
--  capability_policy 补「谁设的」（空 = 老板）；approval_delegations 代批；temp_exceptions 临时破例（只在一个对话里）；org_admins 管理员。
--  三张表都空 = 全部按原来的规则走。
CREATE TABLE IF NOT EXISTS capability_policy (
    enterprise_id INTEGER NOT NULL, subject TEXT NOT NULL, group_key TEXT NOT NULL,
    allowed BOOLEAN NOT NULL, updated_by TEXT DEFAULT '', updated_at TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (enterprise_id, subject, group_key)
);
ALTER TABLE capability_policy ADD COLUMN IF NOT EXISTS granted_by_uid BIGINT;
CREATE TABLE IF NOT EXISTS approval_delegations (
    delegation_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    delegator_uid BIGINT NOT NULL,
    delegate_uid BIGINT NOT NULL CHECK (delegate_uid <> delegator_uid),
    starts_at TIMESTAMPTZ NOT NULL,
    ends_at TIMESTAMPTZ NOT NULL CHECK (ends_at > starts_at),
    caps JSONB NOT NULL DEFAULT '{}',
    allow_unmeasured BOOLEAN NOT NULL DEFAULT FALSE,
    created_by_uid BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    revoked_by VARCHAR(80) NOT NULL DEFAULT '',
    revoke_reason VARCHAR(16) NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_delegation_active
    ON approval_delegations (enterprise_id, delegator_uid) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_delegation_delegate
    ON approval_delegations (enterprise_id, delegate_uid) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS temp_exceptions (
    exception_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    grantee_uid BIGINT NOT NULL,
    granter_uid BIGINT NOT NULL CHECK (granter_uid <> grantee_uid),
    chat_id VARCHAR(120) NOT NULL,
    kind VARCHAR(10) NOT NULL,
    key VARCHAR(32) NOT NULL,
    value NUMERIC(14,4),
    from_ticket INTEGER NOT NULL,
    reason VARCHAR(200) NOT NULL DEFAULT '',
    max_uses INTEGER,
    used_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    revoked_by VARCHAR(80) NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_temp_exc_chat ON temp_exceptions (enterprise_id, chat_id) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS org_admins (
    enterprise_id INTEGER NOT NULL,
    user_id BIGINT NOT NULL,
    scope JSONB NOT NULL,
    created_by_uid BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (enterprise_id, user_id)
);

--  企业红线词（迁移 0008）与简历筛选（迁移 0009）：原来只有迁移文件建、全新装机的这份基线漏了（客户机上加红线词 / 简历打分会报错）。
--  与迁移、代码自愈（shared/legacy_schema）同一份；已存在就什么都不做。
CREATE TABLE IF NOT EXISTS sensitive_terms (
    term      VARCHAR(80) PRIMARY KEY,
    added_by  VARCHAR(80) NOT NULL DEFAULT '',
    added_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS resume_batches (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id BIGINT,
    job_key       TEXT NOT NULL,
    job_title     TEXT NOT NULL,
    jd            TEXT,
    operator      TEXT,
    candidate_n   INT NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS resume_candidates (
    id              BIGSERIAL PRIMARY KEY,
    batch_id        BIGINT NOT NULL REFERENCES resume_batches(id) ON DELETE CASCADE,
    file_name       TEXT,
    name_enc        TEXT,
    contact_enc     TEXT,
    resume_text_enc TEXT,
    raw_file_enc    TEXT,
    score           INT,
    match_level     TEXT,
    recommendation  TEXT,
    result_json     JSONB,
    status          TEXT NOT NULL DEFAULT 'done',
    error_note      TEXT,
    expires_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resume_cand_batch   ON resume_candidates(batch_id);
CREATE INDEX IF NOT EXISTS idx_resume_cand_score   ON resume_candidates(batch_id, score DESC);
CREATE INDEX IF NOT EXISTS idx_resume_cand_expires ON resume_candidates(expires_at) WHERE raw_file_enc IS NOT NULL;

--  ===== 业务小单据统一表（专项小助手 / 面谈纪要 / 询盘 / 自动触发 / 小应用 / 会议问题 / 潜在客户 / 客服预约）=====
--  运行时 shared/biz_store 也会幂等建（三保险同一份 DDL·迁移 0036_biz_docs）。
CREATE TABLE IF NOT EXISTS biz_docs (
    id             BIGSERIAL    PRIMARY KEY,
    enterprise_id  INTEGER,
    kind           VARCHAR(24)  NOT NULL,
    status         VARCHAR(16)  NOT NULL DEFAULT '',
    owner_uid      BIGINT,
    ref            VARCHAR(80)  NOT NULL DEFAULT '',
    data           TEXT         NOT NULL DEFAULT '{}',
    due_at         TIMESTAMPTZ,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_biz_docs_kind  ON biz_docs (enterprise_id, kind, status);
CREATE INDEX IF NOT EXISTS idx_biz_docs_owner ON biz_docs (enterprise_id, kind, owner_uid);
CREATE INDEX IF NOT EXISTS idx_biz_docs_ref   ON biz_docs (enterprise_id, kind, ref);
CREATE INDEX IF NOT EXISTS idx_biz_docs_due   ON biz_docs (kind, due_at) WHERE due_at IS NOT NULL;
--  ===== IM 通道的员工绑定（迁移 0037 同 DDL·运行时 channels/bindings 也幂等建）=====
--  钉钉 / LINE / Zalo / Slack / Teams：一个平台身份只认一个账号、一个账号在一个通道只绑一个身份。
CREATE TABLE IF NOT EXISTS channel_bindings (
    channel   VARCHAR(24)  NOT NULL,
    ext_id    VARCHAR(160) NOT NULL,
    user_id   BIGINT       NOT NULL,
    bound_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (channel, ext_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_channel_bindings_user ON channel_bindings (channel, user_id);

--  ===== 邮件通道（迁移 0038 同 DDL·运行时 channels/email_store 也幂等建）=====
--  来信内容全部加密存·附件只记元数据·默认留 90 天。
CREATE TABLE IF NOT EXISTS email_messages (
    id              BIGSERIAL    PRIMARY KEY,
    enterprise_id   INTEGER,
    mailbox         VARCHAR(200) NOT NULL DEFAULT '',
    uidvalidity     BIGINT       NOT NULL DEFAULT 0,
    uid             BIGINT       NOT NULL,
    message_id      TEXT         NOT NULL DEFAULT '',
    in_reply_to     TEXT         NOT NULL DEFAULT '',
    refs            TEXT         NOT NULL DEFAULT '',
    from_enc        TEXT         NOT NULL DEFAULT '',
    from_hash       TEXT         NOT NULL DEFAULT '',
    subject_enc     TEXT         NOT NULL DEFAULT '',
    body_enc        TEXT         NOT NULL DEFAULT '',
    attachments     JSONB        NOT NULL DEFAULT '[]'::jsonb,
    received_at     TIMESTAMPTZ,
    auto_reason     TEXT         NOT NULL DEFAULT '',
    injection       TEXT         NOT NULL DEFAULT 'none',
    rule_action     TEXT         NOT NULL DEFAULT '',
    status          TEXT         NOT NULL DEFAULT 'new',
    draft_enc       TEXT         NOT NULL DEFAULT '',
    draft_by        TEXT         NOT NULL DEFAULT '',
    draft_at        TIMESTAMPTZ,
    approval_ticket BIGINT,
    sent_at         TIMESTAMPTZ,
    sent_by         BIGINT,
    note            TEXT         NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ  NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_email_messages_uid ON email_messages (mailbox, uidvalidity, uid);
CREATE INDEX IF NOT EXISTS idx_email_messages_ent ON email_messages (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_messages_exp ON email_messages (expires_at);

--  ===== 企业微信侧边栏客户关联（迁移 0039 同 DDL·运行时 wecom/sidebar 也幂等建）=====
CREATE TABLE IF NOT EXISTS wecom_customer_links (
    external_userid VARCHAR(80) PRIMARY KEY,
    enterprise_id   INTEGER,
    customer_id     VARCHAR(20) NOT NULL,
    linked_by       BIGINT,
    linked_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_wecom_customer_links_cust ON wecom_customer_links (customer_id);

--  ===== 短信退订名单（迁移 0040 同 DDL·运行时 shared/sms 也幂等建）=====
CREATE TABLE IF NOT EXISTS sms_optout (
    phone_hash    VARCHAR(64) NOT NULL,
    enterprise_id INTEGER     NOT NULL DEFAULT 0,
    source        TEXT        NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, phone_hash)
);

--  ===== 电商订单统一模型（迁移 0041 同 DDL·运行时 shared/ecom_orders 也幂等建）=====
CREATE TABLE IF NOT EXISTS ecom_orders (
    id             BIGSERIAL     PRIMARY KEY,
    enterprise_id  INTEGER       NOT NULL DEFAULT 0,
    platform       VARCHAR(20)   NOT NULL,
    shop           VARCHAR(80)   NOT NULL DEFAULT '',
    order_no       VARCHAR(80)   NOT NULL,
    status         VARCHAR(20)   NOT NULL DEFAULT 'unknown',
    buyer_enc      TEXT          NOT NULL DEFAULT '',
    buyer_hash     TEXT          NOT NULL DEFAULT '',
    phone_enc      TEXT          NOT NULL DEFAULT '',
    amount         NUMERIC(14,2),
    currency       VARCHAR(8)    NOT NULL DEFAULT 'CNY',
    items          JSONB         NOT NULL DEFAULT '[]'::jsonb,
    tracking_no    VARCHAR(60)   NOT NULL DEFAULT '',
    carrier        VARCHAR(40)   NOT NULL DEFAULT '',
    created_pf     TIMESTAMPTZ,
    paid_at        TIMESTAMPTZ,
    shipped_at     TIMESTAMPTZ,
    source         VARCHAR(20)   NOT NULL DEFAULT 'import',
    imported_at    TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ecom_orders_no ON ecom_orders (enterprise_id, platform, order_no);
CREATE INDEX IF NOT EXISTS idx_ecom_orders_paid ON ecom_orders (enterprise_id, paid_at DESC);

--  ===== 支付和银行流水对账（迁移 0042 同 DDL·运行时 shared/recon 也幂等建）=====
CREATE TABLE IF NOT EXISTS recon_txns (
    id               BIGSERIAL     PRIMARY KEY,
    enterprise_id    INTEGER       NOT NULL DEFAULT 0,
    source           VARCHAR(10)   NOT NULL,
    txn_key          VARCHAR(80)   NOT NULL,
    txn_time         TIMESTAMPTZ,
    amount           NUMERIC(14,2) NOT NULL,
    counterparty_enc TEXT          NOT NULL DEFAULT '',
    memo_enc         TEXT          NOT NULL DEFAULT '',
    ref_no           VARCHAR(80)   NOT NULL DEFAULT '',
    status           VARCHAR(12)   NOT NULL DEFAULT 'unmatched',
    rule             VARCHAR(12)   NOT NULL DEFAULT '',
    order_ref        VARCHAR(120)  NOT NULL DEFAULT '',
    candidates       JSONB         NOT NULL DEFAULT '[]'::jsonb,
    confirmed_by     BIGINT,
    imported_at      TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_recon_txns_key ON recon_txns (enterprise_id, source, txn_key);
CREATE INDEX IF NOT EXISTS idx_recon_txns_status ON recon_txns (enterprise_id, status);
--  单据识别记录（迁移 0043 同 DDL·运行时 shared/doc_records 也幂等建）：
CREATE TABLE IF NOT EXISTS doc_records (
    id            BIGSERIAL    PRIMARY KEY,
    enterprise_id BIGINT,
    user_id       BIGINT       NOT NULL,
    doc_type      VARCHAR(32)  NOT NULL,
    status        VARCHAR(16)  NOT NULL DEFAULT 'pending',
    payload_enc   TEXT         NOT NULL DEFAULT '',
    preview_enc   TEXT         NOT NULL DEFAULT '',
    engine        VARCHAR(16)  NOT NULL DEFAULT '',
    n_check       INTEGER      NOT NULL DEFAULT 0,
    ledger        VARCHAR(16)  NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    decided_at    TIMESTAMPTZ,
    decided_by    BIGINT
);
CREATE INDEX IF NOT EXISTS idx_doc_records_ent_status ON doc_records(enterprise_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_doc_records_user ON doc_records(user_id, created_at DESC);
--  计算沙箱·指标口径库（迁移 0046 同 DDL·运行时 shared/compute_metrics 也幂等建）：老板 / 经理定的口径·同事写程序算数时自动带上。
CREATE TABLE IF NOT EXISTS compute_metrics (
    metric_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    metric_key VARCHAR(40) NOT NULL,
    name VARCHAR(40) NOT NULL,
    definition TEXT NOT NULL DEFAULT '',
    formula TEXT NOT NULL DEFAULT '',
    aliases JSONB NOT NULL DEFAULT '[]'::jsonb,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    version INTEGER NOT NULL DEFAULT 1,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_compute_metrics_live ON compute_metrics (COALESCE(enterprise_id, 0), metric_key) WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_compute_metrics_ent ON compute_metrics (enterprise_id, archived_at);

--  计算沙箱·算法库（迁移 0047 同 DDL·运行时 shared/compute_algos 也幂等建）：算对了的程序起名带版本存下来·程序原文加密。
CREATE TABLE IF NOT EXISTS compute_algos (
    algo_id TEXT PRIMARY KEY,
    enterprise_id INTEGER,
    owner_uid BIGINT NOT NULL,
    name VARCHAR(40) NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    scope VARCHAR(10) NOT NULL DEFAULT 'self',
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    code_enc TEXT NOT NULL,
    code_sha256 TEXT NOT NULL,
    code_len INTEGER NOT NULL DEFAULT 0,
    purpose_enc TEXT NOT NULL DEFAULT '',
    inputs_hint JSONB NOT NULL DEFAULT '[]'::jsonb,
    tool_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
    source TEXT NOT NULL DEFAULT '',
    from_run_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_compute_algos_ver ON compute_algos (COALESCE(enterprise_id, 0), owner_uid, name, version);
CREATE INDEX IF NOT EXISTS idx_compute_algos_ent ON compute_algos (enterprise_id, archived_at);
CREATE INDEX IF NOT EXISTS idx_compute_algos_owner ON compute_algos (owner_uid);

--  计算沙箱·定时重算（迁移 0048 同 DDL·运行时 shared/compute_schedules 也幂等建）：确认后锁定程序指纹·按发起人身份定时跑。
CREATE TABLE IF NOT EXISTS compute_schedules (
    sched_id TEXT PRIMARY KEY,
    enterprise_id INTEGER,
    owner_uid BIGINT NOT NULL,
    name VARCHAR(40) NOT NULL,
    program VARCHAR(60) NOT NULL,
    code_sha256 TEXT NOT NULL,
    params JSONB NOT NULL DEFAULT '{}'::jsonb,
    inputs JSONB NOT NULL DEFAULT '[]'::jsonb,
    cadence VARCHAR(10) NOT NULL,
    weekday SMALLINT,
    monthday SMALLINT,
    hour SMALLINT NOT NULL DEFAULT 7,
    lang VARCHAR(4) NOT NULL DEFAULT 'zh',
    status VARCHAR(10) NOT NULL DEFAULT 'active',
    paused_reason TEXT NOT NULL DEFAULT '',
    next_run_at TIMESTAMPTZ NOT NULL,
    last_run_at TIMESTAMPTZ,
    last_run_id TEXT NOT NULL DEFAULT '',
    last_status VARCHAR(24) NOT NULL DEFAULT '',
    last_summary TEXT NOT NULL DEFAULT '',
    last_files JSONB NOT NULL DEFAULT '[]'::jsonb,
    fail_count INTEGER NOT NULL DEFAULT 0,
    confirmed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_compute_sched_due ON compute_schedules (status, next_run_at);
CREATE INDEX IF NOT EXISTS idx_compute_sched_ent ON compute_schedules (enterprise_id);
CREATE INDEX IF NOT EXISTS idx_compute_sched_owner ON compute_schedules (owner_uid);

--  定期数据快照（迁移 0049 同 DDL·运行时 shared/data_snapshots 也幂等建）：每天 / 每月存一份不能改的加密副本·触发器拒改。
CREATE TABLE IF NOT EXISTS data_snapshots (
    snap_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    dataset VARCHAR(20) NOT NULL,
    period VARCHAR(10) NOT NULL,
    snap_date DATE NOT NULL,
    rows INTEGER NOT NULL DEFAULT 0,
    content_enc TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    prev_sha256 TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_data_snapshots ON data_snapshots (COALESCE(enterprise_id, 0), dataset, period, snap_date);
CREATE INDEX IF NOT EXISTS idx_data_snapshots_exp ON data_snapshots (expires_at);
CREATE OR REPLACE FUNCTION data_snapshots_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'data_snapshots rows cannot be changed';
    END IF;
    IF TG_OP = 'DELETE' AND OLD.expires_at > now() THEN
        RAISE EXCEPTION 'data_snapshots rows cannot be deleted before they expire';
    END IF;
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'data_snapshots cannot be truncated';
    END IF;
    RETURN OLD;
END
$$;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'data_snapshots_guard') THEN
        CREATE TRIGGER data_snapshots_guard BEFORE UPDATE OR DELETE ON data_snapshots
            FOR EACH ROW EXECUTE FUNCTION data_snapshots_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'data_snapshots_no_truncate') THEN
        CREATE TRIGGER data_snapshots_no_truncate BEFORE TRUNCATE ON data_snapshots
            FOR EACH STATEMENT EXECUTE FUNCTION data_snapshots_guard();
    END IF;
END
$$;
--  AI 同事月度表现报告·计数表（迁移 0051 同 DDL·运行时 shared/ai_report 也幂等建）：只有次数，没有对话原文。
CREATE TABLE IF NOT EXISTS ai_report_counters (
    month          CHAR(7)      NOT NULL,
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    agent          VARCHAR(24)  NOT NULL,
    metric         VARCHAR(24)  NOT NULL,
    n              BIGINT       NOT NULL DEFAULT 0,
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (month, enterprise_id, agent, metric)
);
-- ========== 查毒记录（迁移 0058·shared/file_guard.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS file_scan_log (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    user_id BIGINT,
    source VARCHAR(16) NOT NULL DEFAULT '',
    name_enc TEXT NOT NULL DEFAULT '',
    ext VARCHAR(16) NOT NULL DEFAULT '',
    size_bytes BIGINT NOT NULL DEFAULT 0,
    sha256 VARCHAR(64) NOT NULL DEFAULT '',
    state VARCHAR(16) NOT NULL DEFAULT '',
    engine VARCHAR(32) NOT NULL DEFAULT '',
    engine_version VARCHAR(80) NOT NULL DEFAULT '',
    db_version VARCHAR(32) NOT NULL DEFAULT '',
    signature VARCHAR(160) NOT NULL DEFAULT '',
    findings JSONB NOT NULL DEFAULT '[]'::jsonb,
    blocked BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS file_scan_log_ent_idx ON file_scan_log (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS file_scan_log_user_idx ON file_scan_log (user_id);

-- ========== 演示 / 练习企业登记（迁移 0059·shared/demo_enterprise.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS demo_enterprises (
    enterprise_id INTEGER PRIMARY KEY,
    purpose VARCHAR(16) NOT NULL DEFAULT 'sales_demo',
    label VARCHAR(60) NOT NULL DEFAULT '',
    parent_eid INTEGER,
    created_by VARCHAR(80) NOT NULL DEFAULT '',
    seed_version INTEGER NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    reset_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS demo_enterprises_parent_idx ON demo_enterprises (parent_eid);

-- ========== 演练记录（迁移 0060·shared/drill_runs.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS drill_runs (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    kind VARCHAR(16) NOT NULL DEFAULT '',
    status VARCHAR(16) NOT NULL DEFAULT '',
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_by VARCHAR(80) NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS drill_runs_ent_idx ON drill_runs (enterprise_id, kind, created_at DESC);

-- ========== 业务全景（迁移 0061·shared/bizview_store.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS bizview_entities ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, kind VARCHAR(16) NOT NULL, display_name VARCHAR(200) NOT NULL DEFAULT '', norm_name VARCHAR(200) NOT NULL DEFAULT '', core_name VARCHAR(200) NOT NULL DEFAULT '', owner_uid BIGINT, merged_into BIGINT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_bizview_entities_name ON bizview_entities (enterprise_id, kind, core_name);
CREATE INDEX IF NOT EXISTS idx_bizview_entities_owner ON bizview_entities (enterprise_id, owner_uid);
CREATE TABLE IF NOT EXISTS bizview_links ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, entity_id BIGINT NOT NULL, kind VARCHAR(16) NOT NULL, key_type VARCHAR(24) NOT NULL, key_value VARCHAR(200) NOT NULL, source VARCHAR(40) NOT NULL DEFAULT '', linked_by VARCHAR(16) NOT NULL DEFAULT 'auto', confidence REAL NOT NULL DEFAULT 1, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS uq_bizview_links_key ON bizview_links (enterprise_id, kind, key_type, key_value);
CREATE INDEX IF NOT EXISTS idx_bizview_links_entity ON bizview_links (entity_id);
CREATE TABLE IF NOT EXISTS bizview_relations ( enterprise_id INTEGER NOT NULL DEFAULT 0, child_id BIGINT NOT NULL, parent_id BIGINT NOT NULL, rel VARCHAR(24) NOT NULL DEFAULT 'customer', source VARCHAR(40) NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (enterprise_id, child_id, parent_id, rel));
CREATE INDEX IF NOT EXISTS idx_bizview_rel_parent ON bizview_relations (enterprise_id, parent_id);
CREATE TABLE IF NOT EXISTS bizview_assertions ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, entity_id BIGINT NOT NULL, source VARCHAR(40) NOT NULL, source_ref VARCHAR(160) NOT NULL DEFAULT '', field VARCHAR(80) NOT NULL, value_json TEXT NOT NULL DEFAULT 'null', value_fp VARCHAR(64) NOT NULL DEFAULT '', evidence_enc TEXT NOT NULL DEFAULT '', as_of TIMESTAMPTZ, confidence REAL, tainted BOOLEAN NOT NULL DEFAULT FALSE, masked BOOLEAN NOT NULL DEFAULT FALSE, by_uid BIGINT, legal_entity VARCHAR(32) NOT NULL DEFAULT '', currency VARCHAR(8) NOT NULL DEFAULT '', voided_at TIMESTAMPTZ, void_reason VARCHAR(120) NOT NULL DEFAULT '', recorded_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_bizview_assert_entity ON bizview_assertions (enterprise_id, entity_id, field, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_bizview_assert_src ON bizview_assertions (enterprise_id, source, source_ref);
CREATE TABLE IF NOT EXISTS bizview_pending ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, kind VARCHAR(16) NOT NULL, entity_a BIGINT NOT NULL, entity_b BIGINT NOT NULL, score REAL NOT NULL DEFAULT 0, reasons TEXT NOT NULL DEFAULT '', status VARCHAR(12) NOT NULL DEFAULT 'pending', created_at TIMESTAMPTZ NOT NULL DEFAULT now(), decided_at TIMESTAMPTZ, decided_by BIGINT);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bizview_pending_pair ON bizview_pending (enterprise_id, entity_a, entity_b);
CREATE INDEX IF NOT EXISTS idx_bizview_pending_status ON bizview_pending (enterprise_id, status, created_at DESC);
CREATE TABLE IF NOT EXISTS bizview_rules ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, rule_json TEXT NOT NULL, status VARCHAR(12) NOT NULL DEFAULT 'active', created_by BIGINT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_bizview_rules_ent ON bizview_rules (enterprise_id, status);
CREATE TABLE IF NOT EXISTS bizview_settings ( enterprise_id INTEGER PRIMARY KEY, settings_json TEXT NOT NULL DEFAULT '{}', updated_by BIGINT, updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS bizview_sync_state ( enterprise_id INTEGER NOT NULL DEFAULT 0, source_ref VARCHAR(160) NOT NULL, digest VARCHAR(64) NOT NULL DEFAULT '', updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (enterprise_id, source_ref));

-- ========== 自动化治理（迁移 0062·shared/governance.DDL + shared/ai_worklog.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS gov_action_risk (
    enterprise_id INTEGER NOT NULL,
    action_key VARCHAR(48) NOT NULL,
    level VARCHAR(8) NOT NULL,
    updated_by_uid BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, action_key)
);
CREATE TABLE IF NOT EXISTS gov_settings (
    enterprise_id INTEGER PRIMARY KEY,
    risk_amount_line NUMERIC(14,2),
    updated_by_uid BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS approval_rules (
    rule_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    name VARCHAR(80) NOT NULL DEFAULT '',
    cond JSONB NOT NULL DEFAULT '{}'::jsonb,
    action VARCHAR(16) NOT NULL,
    approver_uids BIGINT[] NOT NULL DEFAULT '{}',
    sort_no INTEGER NOT NULL DEFAULT 0,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_by_uid BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_approval_rules_ent ON approval_rules (enterprise_id, enabled, sort_no);
CREATE TABLE IF NOT EXISTS gov_breaker (
    enterprise_id INTEGER NOT NULL,
    category VARCHAR(24) NOT NULL,
    per_hour INTEGER,
    per_day INTEGER,
    paused BOOLEAN NOT NULL DEFAULT FALSE,
    paused_reason VARCHAR(200) NOT NULL DEFAULT '',
    paused_at TIMESTAMPTZ,
    updated_by_uid BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, category)
);
CREATE TABLE IF NOT EXISTS ai_work_log (
    log_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    action_key VARCHAR(48) NOT NULL,
    category VARCHAR(24) NOT NULL DEFAULT '',
    level VARCHAR(8) NOT NULL DEFAULT 'low',
    actor VARCHAR(40) NOT NULL DEFAULT '',
    actor_uid BIGINT,
    owner_uid BIGINT,
    summary TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '',
    basis TEXT NOT NULL DEFAULT '',
    ok BOOLEAN NOT NULL DEFAULT TRUE,
    result VARCHAR(200) NOT NULL DEFAULT '',
    undo_kind VARCHAR(48) NOT NULL DEFAULT '',
    undo_args TEXT NOT NULL DEFAULT '',
    undo_status VARCHAR(10) NOT NULL DEFAULT 'none',
    undo_until TIMESTAMPTZ,
    undone_by_uid BIGINT,
    undone_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_work_log_ent ON ai_work_log (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_work_log_cat ON ai_work_log (enterprise_id, category, created_at DESC);

-- ========== 全渠道客户身份（迁移 0063·shared/omni_link.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS omni_identity_links (
    id             BIGSERIAL    PRIMARY KEY,
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    channel        VARCHAR(24)  NOT NULL,
    channel_uid    VARCHAR(64)  NOT NULL,
    status         VARCHAR(12)  NOT NULL DEFAULT 'unlinked',
    entity_id      BIGINT,
    confidence     REAL         NOT NULL DEFAULT 0,
    candidates     JSONB        NOT NULL DEFAULT '[]'::jsonb,
    hints          JSONB        NOT NULL DEFAULT '{}'::jsonb,
    hints_sig      VARCHAR(32)  NOT NULL DEFAULT '',
    label_enc      TEXT         NOT NULL DEFAULT '',
    first_seen     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_seen      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    resolved_at    TIMESTAMPTZ,
    decided_by     BIGINT,
    decided_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_omni_identity ON omni_identity_links (enterprise_id, channel, channel_uid);
CREATE INDEX IF NOT EXISTS idx_omni_identity_status ON omni_identity_links (enterprise_id, status);
CREATE INDEX IF NOT EXISTS idx_omni_identity_entity ON omni_identity_links (enterprise_id, entity_id);
CREATE TABLE IF NOT EXISTS omni_customer_owners (
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    entity_id      BIGINT       NOT NULL,
    user_id        BIGINT       NOT NULL,
    via            VARCHAR(24)  NOT NULL DEFAULT '',
    first_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, entity_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_omni_owner_user ON omni_customer_owners (enterprise_id, user_id);

-- ========== 进销存 / 财务软件导入批次（迁移 0064·shared/erp_batches.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS erp_import_batches (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    source VARCHAR(40) NOT NULL DEFAULT '',
    vendor VARCHAR(40) NOT NULL DEFAULT '',
    edition VARCHAR(40) NOT NULL DEFAULT '',
    kind VARCHAR(16) NOT NULL DEFAULT '',
    via VARCHAR(8) NOT NULL DEFAULT 'file',
    name_enc TEXT NOT NULL DEFAULT '',
    sha256 VARCHAR(64) NOT NULL DEFAULT '',
    mapping JSONB NOT NULL DEFAULT '{}'::jsonb,
    rows_total INTEGER NOT NULL DEFAULT 0,
    rows_done INTEGER NOT NULL DEFAULT 0,
    assertions INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    masked INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    tainted INTEGER NOT NULL DEFAULT 0,
    status VARCHAR(16) NOT NULL DEFAULT 'running',
    void_state VARCHAR(16) NOT NULL DEFAULT '',
    voided INTEGER NOT NULL DEFAULT 0,
    created_by BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_by BIGINT,
    revoked_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS erp_import_batches_ent_idx ON erp_import_batches (enterprise_id, created_at DESC);
-- ========== 经营分析数据（迁移 0065·shared/insights_data._DDL 同一份）==========
CREATE TABLE IF NOT EXISTS insight_rows (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    dataset VARCHAR(16) NOT NULL,
    batch_id BIGINT NOT NULL,
    row_key VARCHAR(64) NOT NULL,
    row_date DATE,
    party VARCHAR(200) NOT NULL DEFAULT '',
    item VARCHAR(200) NOT NULL DEFAULT '',
    item_code VARCHAR(80) NOT NULL DEFAULT '',
    ref_no VARCHAR(80) NOT NULL DEFAULT '',
    qty NUMERIC(18,4),
    amount NUMERIC(16,2),
    cost NUMERIC(16,2),
    extra JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_insight_rows_key ON insight_rows (COALESCE(enterprise_id, 0), dataset, row_key);
CREATE INDEX IF NOT EXISTS idx_insight_rows_ds ON insight_rows (enterprise_id, dataset, row_date);
CREATE INDEX IF NOT EXISTS idx_insight_rows_batch ON insight_rows (enterprise_id, batch_id);

-- ========== 开放接口（迁移 0066·shared/open_api_keys.DDL / shared/open_api_jobs.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS open_api_keys (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL UNIQUE,
    secret_hash VARCHAR(64) NOT NULL,
    name VARCHAR(60) NOT NULL DEFAULT '',
    subject_uid INTEGER NOT NULL,
    scopes JSONB NOT NULL DEFAULT '[]'::jsonb,
    per_min INTEGER NOT NULL DEFAULT 30,
    per_day INTEGER NOT NULL DEFAULT 2000,
    ip_allow JSONB NOT NULL DEFAULT '[]'::jsonb,
    expires_at TIMESTAMPTZ,
    status VARCHAR(12) NOT NULL DEFAULT 'active',
    hook_secret TEXT NOT NULL DEFAULT '',
    created_by_uid INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    revoked_by_uid INTEGER,
    rotated_from VARCHAR(24) NOT NULL DEFAULT '',
    last_used_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS open_api_keys_ent_idx ON open_api_keys (enterprise_id, status);
CREATE TABLE IF NOT EXISTS open_api_calls (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL DEFAULT '',
    endpoint VARCHAR(40) NOT NULL DEFAULT '',
    status_code INTEGER NOT NULL DEFAULT 0,
    ms INTEGER NOT NULL DEFAULT 0,
    billable BOOLEAN NOT NULL DEFAULT FALSE,
    job_id VARCHAR(40) NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS open_api_calls_key_idx ON open_api_calls (enterprise_id, key_id, created_at DESC);
CREATE TABLE IF NOT EXISTS open_api_jobs (
    id BIGSERIAL PRIMARY KEY,
    job_id VARCHAR(40) NOT NULL UNIQUE,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL DEFAULT '',
    kind VARCHAR(24) NOT NULL DEFAULT '',
    status VARCHAR(12) NOT NULL DEFAULT 'queued',
    result TEXT NOT NULL DEFAULT '',
    error VARCHAR(300) NOT NULL DEFAULT '',
    callback_url TEXT NOT NULL DEFAULT '',
    callback_state VARCHAR(12) NOT NULL DEFAULT '',
    callback_attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS open_api_jobs_ent_idx ON open_api_jobs (enterprise_id, key_id, created_at DESC);
CREATE TABLE IF NOT EXISTS open_api_hooks (
    id BIGSERIAL PRIMARY KEY,
    hook_id VARCHAR(40) NOT NULL UNIQUE,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL DEFAULT '',
    event VARCHAR(40) NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS open_api_hooks_ent_idx ON open_api_hooks (enterprise_id, event);

-- ========== 员工个人接入令牌（迁移 0067·shared/mcp_tokens.DDL 同一份）==========
CREATE TABLE IF NOT EXISTS mcp_tokens (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    token_id VARCHAR(24) NOT NULL UNIQUE,
    secret_hash VARCHAR(64) NOT NULL,
    user_uid INTEGER NOT NULL,
    name VARCHAR(60) NOT NULL DEFAULT '',
    status VARCHAR(12) NOT NULL DEFAULT 'active',
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    last_used_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS mcp_tokens_user_idx ON mcp_tokens (enterprise_id, user_uid, status);

--  ===== CRM 连接器（迁移 0068 同 DDL·运行时 shared/crm_store 也幂等建）=====
CREATE TABLE IF NOT EXISTS crm_records (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    kind              VARCHAR(12)   NOT NULL,
    external_id       VARCHAR(128)  NOT NULL,
    name              VARCHAR(200)  NOT NULL DEFAULT '',
    data              JSONB         NOT NULL DEFAULT '{}'::jsonb,
    refs              JSONB         NOT NULL DEFAULT '{}'::jsonb,
    pii_enc           TEXT          NOT NULL DEFAULT '',
    email_fp          VARCHAR(64)   NOT NULL DEFAULT '',
    phone_fp          VARCHAR(64)   NOT NULL DEFAULT '',
    rx_hit            BOOLEAN       NOT NULL DEFAULT FALSE,
    tainted           BOOLEAN       NOT NULL DEFAULT FALSE,
    remote_updated_at TIMESTAMPTZ,
    synced_at         TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_crm_records ON crm_records (enterprise_id, provider, kind, external_id);
CREATE INDEX IF NOT EXISTS idx_crm_records_name ON crm_records (enterprise_id, kind, name);
CREATE TABLE IF NOT EXISTS crm_links (
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    external_id       VARCHAR(128)  NOT NULL,
    customer_id       VARCHAR(64)   NOT NULL,
    method            VARCHAR(20)   NOT NULL DEFAULT 'name',
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, provider, external_id)
);
CREATE TABLE IF NOT EXISTS crm_writes (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    action            VARCHAR(20)   NOT NULL,
    target_kind       VARCHAR(12)   NOT NULL DEFAULT '',
    target_ext_id     VARCHAR(128)  NOT NULL DEFAULT '',
    payload           JSONB         NOT NULL DEFAULT '{}'::jsonb,
    status            VARCHAR(20)   NOT NULL DEFAULT 'proposed',
    result_ext_id     VARCHAR(128)  NOT NULL DEFAULT '',
    error             VARCHAR(200)  NOT NULL DEFAULT '',
    by_uid            BIGINT,
    chat_id           VARCHAR(200)  NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    done_at           TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_crm_writes_ent ON crm_writes (enterprise_id, created_at DESC);
CREATE TABLE IF NOT EXISTS crm_sync_log (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    run_by            VARCHAR(12)   NOT NULL DEFAULT 'auto',
    started_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ,
    ok                BOOLEAN,
    kind              VARCHAR(40)   NOT NULL DEFAULT '',
    got               JSONB         NOT NULL DEFAULT '{}'::jsonb,
    pending           BOOLEAN       NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_crm_sync_log ON crm_sync_log (enterprise_id, provider, started_at DESC);

-- ════════════════════════════════════════════════════════════════════════════
--  记忆把关（迁移 0069 同 DDL·运行时 shared/memory_guard 也幂等建）：业务做法待老板处理 + 记忆与公司规矩冲突记录·按企业隔离。
-- ════════════════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS biz_practice_inbox (
    id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, owner_key VARCHAR(96) NOT NULL DEFAULT '', speaker_uid BIGINT,
    summary TEXT NOT NULL, quote TEXT NOT NULL DEFAULT '', content_hash VARCHAR(32) NOT NULL,
    source_agent VARCHAR(32) NOT NULL DEFAULT '', via VARCHAR(8) NOT NULL DEFAULT 'rule',
    status VARCHAR(12) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','adopted','corrected','ignored')),
    seen_count INTEGER NOT NULL DEFAULT 1, decided_by_uid BIGINT, decided_at TIMESTAMPTZ, rule_memory_id BIGINT,
    delivered BOOLEAN, notified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_biz_practice_inbox_ent ON biz_practice_inbox (enterprise_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_biz_practice_inbox_owner ON biz_practice_inbox (owner_key);
CREATE UNIQUE INDEX IF NOT EXISTS uq_biz_practice_inbox_pending ON biz_practice_inbox
    (COALESCE(enterprise_id, -1), owner_key, content_hash) WHERE status = 'pending';
CREATE TABLE IF NOT EXISTS memory_rule_conflicts (
    id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, mem_kind VARCHAR(8) NOT NULL, mem_id BIGINT NOT NULL,
    owner_key VARCHAR(96), mem_hash VARCHAR(32) NOT NULL, rule_hash VARCHAR(32) NOT NULL,
    rule_text TEXT NOT NULL DEFAULT '', rule_src VARCHAR(12) NOT NULL DEFAULT '', topics VARCHAR(120) NOT NULL DEFAULT '',
    via VARCHAR(8) NOT NULL DEFAULT 'rule',
    status VARCHAR(12) NOT NULL DEFAULT 'conflict' CHECK (status IN ('conflict','dismissed')),
    decided_by_uid BIGINT, notified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS uq_memory_rule_conflicts ON memory_rule_conflicts
    (COALESCE(enterprise_id, -1), mem_kind, mem_id);
CREATE INDEX IF NOT EXISTS idx_memory_rule_conflicts_owner ON memory_rule_conflicts (owner_key);
--  数据快照可以删（迁移 0070 同 DDL·运行时 shared/data_snapshots 也幂等执行）：每删一份先记一行删除记录；触发器函数第二版只放行有删除记录的提前删除。
CREATE TABLE IF NOT EXISTS data_snapshot_erasures (
    erase_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    snap_id BIGINT NOT NULL,
    dataset VARCHAR(20) NOT NULL,
    period VARCHAR(10) NOT NULL,
    snap_date DATE NOT NULL,
    link_sha256 TEXT NOT NULL,
    prev_sha256 TEXT NOT NULL DEFAULT '',
    reason VARCHAR(20) NOT NULL DEFAULT 'boss',
    by_uid BIGINT,
    batch_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_data_snapshot_erasures_snap ON data_snapshot_erasures (snap_id);
CREATE INDEX IF NOT EXISTS idx_data_snapshot_erasures_ent ON data_snapshot_erasures (enterprise_id, dataset, period, snap_date);
CREATE OR REPLACE FUNCTION data_snapshots_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'data_snapshots rows cannot be changed';
    END IF;
    IF TG_OP = 'DELETE' AND OLD.expires_at > now() THEN
        IF NOT EXISTS (SELECT 1 FROM data_snapshot_erasures e WHERE e.snap_id = OLD.snap_id) THEN
            RAISE EXCEPTION 'data_snapshots rows cannot be deleted before they expire without an erasure record';
        END IF;
    END IF;
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'data_snapshots cannot be truncated';
    END IF;
    RETURN OLD;
END
$$;

-- 早年只在写入那一步才补的列（与 shared/legacy_schema.LATE_COLUMNS_DDL 相同）：全新装机一次建齐
ALTER TABLE sensitive_terms ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;
ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decision TEXT DEFAULT '';
ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decided_by TEXT DEFAULT '';
ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ;
ALTER TABLE kb_self_tests ADD COLUMN IF NOT EXISTS detail_json TEXT;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS feishu_bind_app_id TEXT DEFAULT '';
