-- 0008 价格红线企业可配：企业自定的"敏感品类/品种"叠加名单。
-- 单企业私有实例 → 实例级全局。代码默认名单(受管制/敏感品类)永远是地板、不存这,
-- 这里只存企业额外叠加的(只增不削弱价格红线)。
CREATE TABLE IF NOT EXISTS sensitive_terms (
    term      VARCHAR(80) PRIMARY KEY,
    added_by  VARCHAR(80) NOT NULL DEFAULT '',
    added_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
