-- 由 research_graph/schema.proto 生成。修改源文件后运行 python3 tools/generate_schema.py。
-- SQLite 保存枚举名称，取值由 CHECK 约束。枚举值 0 表示消息未指定，1 是数据库默认值。

-- Status
--   CONJECTURE  尚未验证的猜想
--   REVIEWED  已评审，仍待验证
--   FORMALLY_VERIFIED  已直接证明，或由已验证的推理及其全部前提推出
--   DISPROVED  已证明该命题或整条条件推理的否定

-- 一个命题只有一个当前状态。把该命题作为推理前提时，它的状态保持不变。
CREATE TABLE Proposition (
    id TEXT PRIMARY KEY NOT NULL,               -- 其他记录引用的命题 ID
    statement TEXT NOT NULL,                    -- 命题原文，数据库按全文精确去重
    status ENUM NOT NULL DEFAULT 'CONJECTURE',  -- 命题本身的逻辑状态
    CHECK (status IN ('CONJECTURE', 'REVIEWED', 'FORMALLY_VERIFIED', 'DISPROVED'))
);

-- [P, Q] ⇒ R 的验证只说明 P、Q 足以推出 R。它不决定这三个命题各自的状态。
CREATE TABLE Inference (
    id TEXT PRIMARY KEY NOT NULL,               -- 推理 ID
    premises TEXT NOT NULL DEFAULT '[]',        -- 不重复的命题 ID，按证明引用前提的顺序排列，空列表表示无前提
    conclusion TEXT NOT NULL,                   -- 结论的命题 ID
    status ENUM NOT NULL DEFAULT 'CONJECTURE',  -- 整条条件推理的逻辑状态
    proposed_technique TEXT,                    -- 建议尝试的证明方法
    CHECK (json_valid(premises) AND json_type(premises) = 'array'),
    CHECK (status IN ('CONJECTURE', 'REVIEWED', 'FORMALLY_VERIFIED', 'DISPROVED')),
    FOREIGN KEY (conclusion) REFERENCES Proposition(id)
);

-- Proof.Status
--   DRAFT  草稿
--   REVIEWED  已人工评审
--   LEAN_VERIFIED  预留给 Lean 验证器
--   FORMALLY_VERIFIED  内置命题逻辑验证器已核验
--   REVOKED  已撤销，保留证明记录但不再作为有效依据

-- 每份证明只针对一个命题或一条推理，同一目标可以有多份证明。证伪时以否定命题为目标。
-- 入库时自然语言论证和 Lean 源码至少提供一项，已验证或已撤销的证明必须保留源码。
CREATE TABLE Proof (
    id TEXT PRIMARY KEY NOT NULL,               -- 证明的唯一 ID，供查询或撤销使用
    proposition_id TEXT,                        -- 要证明的命题 ID，证明推理时留空
    inference_id TEXT,                          -- 要证明的推理 ID，证明命题时留空
    natural_language TEXT,                      -- 自然语言论证
    lean_code TEXT,                             -- Lean 源码，保存源码不会改变验证状态
    status ENUM NOT NULL DEFAULT 'DRAFT',       -- 这份证明的状态
    CHECK (status IN ('DRAFT', 'REVIEWED', 'LEAN_VERIFIED', 'FORMALLY_VERIFIED', 'REVOKED')),
    CHECK ((proposition_id IS NOT NULL) + (inference_id IS NOT NULL) = 1),
    FOREIGN KEY (proposition_id) REFERENCES Proposition(id),
    FOREIGN KEY (inference_id) REFERENCES Inference(id),
    CHECK (natural_language IS NULL OR length(trim(natural_language)) > 0),
    CHECK (lean_code IS NULL OR length(trim(lean_code)) > 0),
    CHECK (natural_language IS NOT NULL OR lean_code IS NOT NULL),
    CHECK (status NOT IN ('LEAN_VERIFIED', 'FORMALLY_VERIFIED', 'REVOKED') OR lean_code IS NOT NULL)
);

-- 只防止重复录入完全相同的文本。写法不同的等价命题仍可分别保存。
CREATE UNIQUE INDEX statement_identity ON Proposition(statement);

-- 沿结论反查所有可能的推理路径。
CREATE INDEX incoming ON Inference(conclusion);
