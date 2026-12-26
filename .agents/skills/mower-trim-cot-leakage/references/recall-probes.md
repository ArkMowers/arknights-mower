# Recall Probes

Probes locate candidates; they do not define leakage. Calibrate each probe on the positive and near-miss pair below before trusting its output, then judge every hit with the [test](../SKILL.md#the-test). Replace `<scope>` with the confirmed scope; the globs keep frozen records and evaluation inputs out.

```bash
rg -n --hidden -i -g '!.agents/notes/archived/**' -g '!**/evals/**' \
  '\b(no longer|used to|previously|the old [a-z]+|this (pr|commit|patch)|a later pr|in this stack|rejected in review|review round|reviewer (asked|found|noted|confirmed)|for now|should be enough|two-axis review)\b' <scope>

rg -n --hidden -g '!.agents/notes/archived/**' -g '!**/evals/**' \
  '(原来|此前|不再|改为|本次|这次|本轮|上一轮|第[一二三四五0-9]+轮|上一稿|初稿|评审意见|按评审|方案 ?[A-Z]\b|暂时|先这样)' <scope>

rg -n --hidden -g '!.agents/notes/archived/**' -g '!**/evals/**' \
  '\((decision|决策|方案|audit|step|§) ?[0-9A-Z]' <scope>
```

## Calibration

| Probe term | Positive (rewrite) | Near-miss (keep) |
| :--- | :--- | :--- |
| `review round` | "The review round tightens the shared contract." | "Review feedback threads are answered with the current commit." (a rule about reviews) |
| `used to` | A comment naming "the sentence that used to sit in the notice" | "The value used to compute the deadline" (a purpose clause) |
| `no longer` | "The scheduler no longer waits a minute." | "A saved name that no longer matches is not a binding." (runtime state) |
| `previously` | "Previously the menu was pinned to the trigger." | "Previously imported files keep their identifiers." (compatibility) |
| `本轮` | 验证一节写"本轮没有新增真实设备观察" | 调度说明中的"本轮巡检"（运行时的一次巡检） |
| `此前` | "此前使用固定间隔" | "此前读取的样本仍然有效"（运行时的先后关系） |
| `本次` | 子系统说明写"本次修复改为……" | PR 正文的"本次修复"（变更描述体裁） |

Chinese probes match many ordinary clauses; read the whole sentence before classifying.
