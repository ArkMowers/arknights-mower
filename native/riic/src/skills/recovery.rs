//! Dormitory recovery, including the persistent recipient of a single-target skill.
use super::*;
use smallvec::SmallVec;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Choice {
    room: Room,
    pub provider: Op,
    pub target: Op,
    provider_slot: Slot,
    target_slot: Slot,
    provider_version: u32,
    target_version: u32,
}
pub(super) type Choices = SmallVec<[Choice; 8]>;
pub(super) type Residents = SmallVec<[Op; WIDTH]>;

fn eligible(v: View, ids: &[Op], provider: Op) -> Residents {
    let mut candidates: Residents = ids
        .iter()
        .copied()
        .filter(|&id| {
            id != provider && v.mood[id] < 24. - EPS && !v.book.profiles[id].fixed_recovery
        })
        .collect();
    if candidates.len() != 1 {
        candidates.retain(|&mut op| !v.game.ops[op].single_recovery);
    }
    candidates
}

fn lowest(v: View, candidates: &[Op]) -> Op {
    candidates
        .iter()
        .copied()
        .min_by(|&a, &b| v.mood[a].total_cmp(&v.mood[b]))
        .unwrap_or(NONE)
}

pub(super) fn select(
    v: View,
    choices: &mut Choices,
    targets: &mut [Op],
    confirmed: &[Op],
    positions: &[Position],
    versions: &[u32],
) {
    let mut next = Choices::new();
    targets.fill(NONE);
    for r in DORM..OUTPUT {
        let ids: Residents = v.present(r).collect();
        for &provider in &ids {
            if !v.game.ops[provider].single_recovery {
                continue;
            }
            let candidates = eligible(v, &ids, provider);
            if candidates.is_empty() {
                continue;
            }
            let fixed = confirmed.get(provider).copied().unwrap_or(NONE);
            // Physical occupants move before their cards are read. Both the
            // previous choice and a confirmed target belong to one dormitory.
            if candidates.contains(&fixed) && room(positions[provider].slot()) == r {
                targets[provider] = fixed;
                continue;
            }
            let choice = |target: Op| Choice {
                room: r,
                provider,
                target,
                provider_slot: positions[provider].slot(),
                target_slot: positions[target].slot(),
                provider_version: versions[provider],
                target_version: versions[target],
            };
            let retained = choices.iter().find(|prev| {
                prev.provider == provider
                    && candidates.contains(&prev.target)
                    && **prev == choice(prev.target)
            });
            let selected = retained
                .copied()
                .unwrap_or_else(|| choice(lowest(v, &candidates)));
            targets[provider] = selected.target;
            next.push(selected);
        }
    }
    *choices = next;
}

pub(super) fn filler_targets(v: View, ids: &[Op], targets: &mut [Op]) {
    for &provider in ids {
        if v.game.ops[provider].single_recovery {
            targets[provider] = lowest(v, &eligible(v, ids, provider));
        }
    }
}

#[derive(Default, Copy, Clone)]
struct Bonus {
    all: f64,
    single: f64,
    personal: f64,
    tired: f64,
}
impl Bonus {
    fn combined(self, base: f64, central: f64) -> f64 {
        base + central + self.all + self.single + self.personal + self.tired
    }
}

fn base_rate(level: f64) -> f64 {
    1.5 + level * 0.1 + level * 1000. * 0.0004
}

/// A projected move can remove any positive grant. Only the level, personal
/// penalties and an explicitly fixed rate survive the conservative forecast.
pub(super) fn forecast(v: View, out: &mut [f64]) {
    for r in DORM..OUTPUT {
        let level = v.layout.levels[r] as f64;
        let base = base_rate(level);
        for op in v.present(r) {
            let profile = &v.book.profiles[op];
            out[op] = if level == 0. {
                0.
            } else if profile.fixed_recovery {
                2.
            } else {
                base + profile.personal_penalty
            };
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub(super) enum SingleBonus {
    None,
    Hunter,
    Ceylon,
    Gavial,
    BluePoison,
    Sami,
    Laterano,
}

impl SingleBonus {
    fn applies(self, v: View, target: Op) -> bool {
        match self {
            Self::None => false,
            Self::Hunter => v.tag(target, MonsterHunter) || v.tag(target, BubbleHunter),
            Self::Ceylon => v.game.name(target) == "锡兰",
            Self::Gavial => v.game.name(target) == "嘉维尔",
            Self::BluePoison => v.game.name(target) == "蓝毒",
            Self::Sami => v.tag(target, Sami),
            Self::Laterano => v.tag(target, Laterano),
        }
    }
}

#[derive(Clone, Copy, Debug, Default)]
pub(super) enum DormEffect {
    #[default]
    Skip,
    Split,
    Dungeon,
    Medics,
    Power {
        upgraded: bool,
    },
    Office {
        high_base: bool,
        high_step: bool,
    },
    Unfinished {
        high_base: bool,
    },
    Level,
    Resonance,
    Sui,
    Roommates,
    Tired(u8),
    Standard(SingleBonus),
}

impl DormEffect {
    pub fn compile(id: &str) -> Self {
        match id {
            "dorm_recExcludeOther[000]" | "dorm_exchangeAp[000]" | "dorm_rec_toone[000]" => {
                Self::Skip
            }
            "dorm_rec_all&single[000]" => Self::Split,
            "dorm_rec_all&tag[000]" => Self::Dungeon,
            "dorm_rec_all&profession[000]" => Self::Medics,
            _ if id.starts_with("dorm_powToRecAll[") => Self::Power {
                upgraded: id == "dorm_powToRecAll[010]",
            },
            _ if id.starts_with("dorm_hireToRecAll[") => Self::Office {
                high_base: id == "dorm_hireToRecAll[000]",
                high_step: id == "dorm_hireToRecAll[021]",
            },
            "dorm_rec_all&unfull[001]" => Self::Unfinished { high_base: true },
            "dorm_rec_all&unfull[100]" => Self::Unfinished { high_base: false },
            "dorm_rec_all&lv[100]" => Self::Level,
            "dorm_rec_all&bd[000]" => Self::Resonance,
            "dorm_rec_all&group[000]" => Self::Sui,
            _ if id.starts_with("dorm_rec_oneself2[") => Self::Roommates,
            "dorm_rec_all&tired[000]" => Self::Tired(18),
            "dorm_rec_all&tired[100]" => Self::Tired(20),
            _ => Self::Standard(match id {
                "dorm_rec_single&tag[000]" => SingleBonus::Hunter,
                "dorm_rec_single_P[000]" => SingleBonus::Ceylon,
                "dorm_rec_single_P[001]" => SingleBonus::Gavial,
                "dorm_rec_single_P[002]" => SingleBonus::BluePoison,
                "dorm_rec_single_power[000]" => SingleBonus::Sami,
                "dorm_rec_single_power[001]" => SingleBonus::Laterano,
                _ => SingleBonus::None,
            }),
        }
    }
}

pub(super) fn dorm_rates(
    v: View,
    g: &Global,
    r: Room,
    ids: &[Op],
    targets: &[Op],
    diag: &mut Diagnostics,
) -> [f64; WIDTH] {
    let mut bonus = [Bonus::default(); WIDTH];
    let mut rates = [0.; WIDTH];
    let level = v.layout.levels[r] as f64;
    if ids.is_empty() || level == 0. {
        return rates;
    }
    let base = base_rate(level);
    let unfinished = || ids.iter().filter(|&&op| v.mood[op] < 24. - EPS).count();
    let mut shared: f64 = 0.;
    for (i, &provider) in ids.iter().enumerate() {
        if !v.book.profiles[provider].has_dorm_skill {
            continue;
        }
        for (skill, buff) in v.skills(provider, r) {
            let all = match buff.dorm_effect {
                DormEffect::Skip => continue,
                DormEffect::Split => {
                    let unfinished = unfinished();
                    for (j, &op) in ids.iter().enumerate() {
                        if v.mood[op] >= 24. - EPS || (unfinished == 1 && op == provider) {
                            continue;
                        }
                        if unfinished == 1 {
                            bonus[j].single = bonus[j].single.max(0.8);
                        } else {
                            bonus[j].all = bonus[j].all.max(0.8 / unfinished as f64);
                        }
                    }
                    continue;
                }
                DormEffect::Dungeon => {
                    for (j, &op) in ids.iter().enumerate() {
                        bonus[j].all =
                            bonus[j]
                                .all
                                .max(if v.tag(op, Dungeon) { 0.3 } else { 0.15 });
                    }
                    continue;
                }
                DormEffect::Medics => 0.06 * g.count(WanderingMedic).min(4) as f64,
                DormEffect::Power { upgraded } => {
                    (if upgraded { 0.15 } else { 0.1 }) + 0.05 * g.effective_power
                }
                DormEffect::Office {
                    high_base,
                    high_step,
                } => {
                    (if high_base { 0.15 } else { 0.1 })
                        + (if high_step { 0.1 } else { 0.05 }) * v.offices()
                }
                DormEffect::Unfinished { high_base } => {
                    (if high_base { 0.2 } else { 0.1 }) + 0.01 * unfinished() as f64
                }
                DormEffect::Level => 0.15 + 0.02 * level,
                DormEffect::Resonance => 0.2 + 0.01 * (g.resonance / 5.).floor(),
                DormEffect::Sui => 0.06 * g.count(Sui).min(4) as f64,
                DormEffect::Roommates => {
                    bonus[i].personal +=
                        0.7 + 0.05 * v.board.occupants(r).count().saturating_sub(1) as f64;
                    continue;
                }
                DormEffect::Tired(threshold) => {
                    for (j, &op) in ids.iter().enumerate() {
                        if v.mood[op] <= threshold as f64 {
                            bonus[j].tired = 0.1;
                        }
                    }
                    if threshold == 18 { 0.15 } else { 0. }
                }
                DormEffect::Standard(single) => {
                    bonus[i].personal += buff.recovery_self;
                    if buff.recovery_single > 0. {
                        let target = targets[provider];
                        if let Some(j) = ids.iter().position(|&op| op == target) {
                            let extra = if single.applies(v, target) { 0.45 } else { 0. };
                            bonus[j].single = bonus[j].single.max(buff.recovery_single + extra);
                        }
                    }
                    if buff.recovery_room > 0. {
                        let morgan = v.game.name(provider) == "推进之王"
                            && ids.iter().any(|&op| v.game.has(op, "dorm_rec_toone[000]"));
                        if !morgan && !buff.recovery_others {
                            shared = shared.max(buff.recovery_room);
                            continue;
                        }
                        for (j, &op) in ids.iter().enumerate() {
                            if provider == op && buff.recovery_others {
                                continue;
                            }
                            let extra = if morgan && v.tag(op, Glasgow) {
                                0.3
                            } else {
                                0.
                            };
                            bonus[j].all = bonus[j].all.max(buff.recovery_room + extra);
                        }
                    } else if buff.recovery_self == 0.
                        && buff.recovery_single == 0.
                        && skill.description.contains("恢复")
                    {
                        diag.add(
                            "UNQUANTIFIED_RECOVERY",
                            format!(
                                "{}: {}·{} ({})：恢复文案未解析",
                                ROOM_IDS[r],
                                v.game.name(provider),
                                skill.name,
                                skill.buff_id,
                            ),
                        );
                    }
                    continue;
                }
            };
            shared = shared.max(all);
        }
    }
    for (i, &op) in ids.iter().enumerate() {
        bonus[i].all = bonus[i].all.max(shared);
        let central = if v.tag(op, Elite) {
            g.dorm_bonus.max(g.elite_dorm_bonus)
        } else {
            g.dorm_bonus
        };
        rates[i] = if v.book.profiles[op].fixed_recovery {
            2.
        } else {
            bonus[i].combined(base, central)
        };
    }
    rates
}

pub(super) fn recovery(v: View, g: &Global, out: &mut Rates, diag: &mut Diagnostics) {
    for r in DORM..OUTPUT {
        let ids: Residents = v.present(r).collect();
        let values = dorm_rates(v, g, r, &ids, &out.targets, diag);
        for (i, &op) in ids.iter().enumerate() {
            out.recovery[op] = values[i];
        }
    }
}

#[test]
fn split_recovery_competes_with_the_correct_bonus_at_the_full_mood_boundary() {
    let game = GameData::bundled().unwrap();
    let ids = ["黑", "锡兰", "冰酿", "夜莺", "芬"].map(|name| game.lookup(name).unwrap());
    let [schwarz, ceylon, _, _, fang] = ids;
    let mut board = Board::default();
    board.slots[slot(DORM, 0)..slot(DORM + 1, 0)].copy_from_slice(&ids);
    let mut layout = Layout::default();
    layout.kinds[DORM] = Kind::Dormitory;
    layout.levels[DORM] = 3;
    let rates = |ceylon_mood, fang_mood| {
        let mut mood = vec![24.; game.len()];
        mood[ceylon] = ceylon_mood;
        mood[fang] = fang_mood;
        let v = View {
            game: &game,
            book: game.book(),
            layout: &layout,
            board: &board,
            mood: &mood,
        };
        let mut targets = vec![NONE; game.len()];
        filler_targets(v, &ids, &mut targets);
        assert_eq!(
            targets[schwarz],
            if ceylon_mood < 24. - EPS {
                ceylon
            } else {
                fang
            }
        );
        dorm_rates(
            v,
            &Global::default(),
            DORM,
            &ids,
            &targets,
            &mut Diagnostics::default(),
        )
    };
    // One recipient gets a single-target bonus. Two recipients share a room bonus.
    assert_eq!(rates(10., 24. - EPS)[1], 3. + 0.2 + (0.55 + 0.45));
    let split = rates(10., 24. - 2. * EPS);
    assert_eq!(split[1], 3. + 0.4 + (0.55 + 0.45));
    assert_eq!(split[4], 3. + 0.4);
    assert_eq!(rates(24., 10.)[4], 3. + 0.2 + 0.8);
}
