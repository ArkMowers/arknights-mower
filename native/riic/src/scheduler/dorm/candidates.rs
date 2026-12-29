use super::{
    Arrangement, CURRENT, Data, FREE, NONE, Op, OpSet, Resident, TRAIN, capacity, capacity_allows,
    compare, full_at, full_filler, isolation_cost, key, order, resting_key, room, slot, tier,
    tier_with,
};

#[derive(Default, Debug, Clone)]
pub struct Candidates {
    pub recovering: Vec<Op>,
    pub full: Vec<Op>,
    pub unknown: Vec<Op>,
    pub estimated_recovering: Vec<Op>,
    pub filling: Vec<Op>,
}

/// mowerAlphaDormCandidates. All keys belong to this selection only.
/// Rebuild them after any change to occupancy, observations or policy.
pub fn candidates(d: &Data, excluded: OpSet, current: OpSet) -> Candidates {
    select(d, excluded, current, true)
}

enum Pool {
    Recovering,
    Full,
    Unknown,
}

// A card reading only uses the set of eligible peers and their timestamps.
// Each peer's evidence is independent of the order used for bed selection.
pub(crate) fn card_peers(d: &Data, selected: Op) -> Vec<(Op, Option<i64>)> {
    let mut peers = Vec::with_capacity(d.order.len());
    visit(
        d,
        OpSet::default(),
        OpSet::default(),
        true,
        |id, _, _, _, _| {
            if id != selected && d.has(id) {
                peers.push((id, d.obs(id).stamp));
            }
        },
    );
    peers
}

fn visit(
    d: &Data,
    excluded: OpSet,
    current: OpSet,
    filling: bool,
    mut emit: impl FnMut(Op, Pool, u8, Option<f64>, bool),
) {
    let mut referenced = d.rules.fixed_replacements;
    for &op in &d.rules.followers {
        if op != d.plan.fia {
            referenced.extend(d.replacements(op).iter().copied());
        }
    }
    let support = d.at(slot(TRAIN, 0));
    for &id in d.order.iter() {
        if excluded.contains(id) || d.claims.busy.contains(id) || id == support {
            continue;
        }
        let s = d.spec(id);
        if d.pos(id) != NONE && !(current.contains(id) && d.resting(id))
            || s.high() && !d.is_standby(id)
            || d.blacklisted(id)
            || s.workaholic
        {
            continue;
        }
        let filler = d.game().is_filler(id);
        if filler && !filling {
            continue;
        }
        let mood = d.candidate_mood(id);
        if !filler
            && !d.free_excluded(id)
            && (d.claims.excluded.contains(id) || mood.unwrap_or(d.obs(id).mood) >= s.upper)
        {
            continue;
        }
        if s.limit && d.complete(id) {
            continue;
        }
        let dynamic = full_at(d, id, mood);
        let level = tier_with(d, id, Some(&referenced), dynamic);
        if level == 7 {
            continue;
        }
        let low = mood.is_some_and(|m| m < s.upper);
        let accepts_full = filling && !s.high() && !s.limit;
        let pool = if filler {
            Pool::Full
        } else if !d.has_mood(id) {
            if !low && !accepts_full {
                continue;
            }
            Pool::Unknown
        } else if !d.idle_checked(id) && low {
            Pool::Recovering
        } else if accepts_full {
            Pool::Full
        } else {
            continue;
        };
        emit(id, pool, level, mood, dynamic);
    }
}

// Without vacancies alphaFill can only replace an occupant with a registered
// recovery candidate. The public list, including idle peers, is always complete.
fn select(d: &Data, excluded: OpSet, current: OpSet, filling: bool) -> Candidates {
    let mut out = Candidates::default();
    if filling {
        // The catalog contains one filler for each physical bed.
        out.full.reserve(4 * super::WIDTH);
    }
    let mut levels = [6u8; OpSet::LIMIT];
    let mut moods = [0.; OpSet::LIMIT];
    let mut missing = OpSet::default();
    let mut full = OpSet::default();
    visit(
        d,
        excluded,
        current,
        filling,
        |id, pool, level, mood, dynamic| {
            levels[id] = level;
            moods[id] = mood.unwrap_or(24.);
            if dynamic {
                full.insert(id);
            }
            if mood.is_none() {
                missing.insert(id);
            }
            match pool {
                Pool::Recovering => out.recovering.push(id),
                Pool::Full => out.full.push(id),
                Pool::Unknown => out.unknown.push(id),
            }
        },
    );
    // The income simulator always enables mowerDormFillers. The global
    // idle-card search is separate from this list of registered candidates.
    let estimate = |id: Op| (full.contains(id), moods[id], levels[id]);
    let sort = |items: &mut Vec<Op>| items.sort_by(|&a, &b| compare(estimate(a), estimate(b)));
    out.recovering.sort_by(|&a, &b| {
        compare(
            key(d, a, levels[a], moods[a]),
            key(d, b, levels[b], moods[b]),
        )
    });
    sort(&mut out.unknown);
    if filling {
        sort(&mut out.full);
        out.filling
            .reserve_exact(out.recovering.len() + out.full.len() + out.unknown.len());
        out.filling.extend_from_slice(&out.recovering);
        out.filling.extend_from_slice(&out.full);
        out.filling.extend_from_slice(&out.unknown);
        sort(&mut out.filling);
    }
    out.unknown
        .retain(|&id| missing.contains(id) || moods[id] < 24.);
    out.estimated_recovering = out
        .unknown
        .iter()
        .copied()
        .filter(|&id| {
            !missing.contains(id) && moods[id] < if d.has(id) { d.spec(id).upper } else { 24. }
        })
        .collect();
    out
}

pub(super) struct Fill {
    pub plan: Arrangement,
    pub residents: Vec<Op>,
    pub vacancies: u128,
}

/// alphaFill. Vacancies are fixed for this pass. If an isolation preference
/// selects another bed, revisit the original vacancy after the remaining beds.
pub(super) fn fill(d: &mut Data, empty_only: bool, names: OpSet, slots: u128) -> Fill {
    let mut vacancies = 0u128;
    for b in d.beds.iter().filter(|b| {
        !b.group
            && b.name == NONE
            && slots & (1 << b.position) == 0
            && d.effective_free(b, &[], &[])
    }) {
        let actual = d.at(b.position);
        if actual == NONE || d.game().is_filler(actual) {
            vacancies |= 1 << b.position;
        }
    }
    let mut out = Fill {
        plan: Arrangement::default(),
        residents: vec![],
        vacancies,
    };
    let priority_only = empty_only && vacancies == 0;
    let c = select(d, names, OpSet::default(), vacancies != 0);
    let measured: OpSet = c.recovering.iter().copied().collect();
    let unknown: OpSet = c.unknown.iter().copied().collect();
    let mut recovering_names = OpSet::default();
    let mut recovering = c.recovering;
    let mut admit = |&id: &Op| (!priority_only || tier(d, id) <= 3) && recovering_names.insert(id);
    recovering.retain(&mut admit);
    let ordered = recovering.len();
    recovering.extend(
        c.estimated_recovering
            .into_iter()
            .filter(|&id| d.has(id))
            .filter(admit),
    );
    if recovering.is_empty() && (priority_only || c.filling.is_empty()) {
        return out;
    }
    // Filtering measured candidates preserves their existing order.
    if recovering.len() != ordered {
        recovering.sort_by(|&a, &b| compare(resting_key(d, a), resting_key(d, b)));
    }
    let mut full = c
        .filling
        .into_iter()
        .filter(|&id| !measured.contains(id) && !unknown.contains(id));
    let mut beds = order(d, &[]);
    let mut rank = [Resident::default(); 4 * super::WIDTH];
    for &i in &beds {
        let id = d.beds[i].name;
        rank[i] = if vacancies == 0 {
            Resident::read(d, id)
        } else {
            Resident {
                tier: 0,
                filler: full_filler(d, id),
            }
        };
    }
    beds.sort_by_key(|&i| (!rank[i].filler, 7 - rank[i].tier));
    let mut cursor = 0;
    while cursor < beds.len() {
        let index = beds[cursor];
        cursor += 1;
        let b = d.beds[index];
        let s = b.position;
        if slots & (1 << s) != 0
            || !d.effective_free(&b, &[], &[])
            || !matches!(out.plan.get(s), CURRENT | NONE)
        {
            continue;
        }
        let mut incoming = if vacancies != 0 {
            if vacancies & (1 << s) == 0 {
                continue;
            }
            recovering
                .iter()
                .position(|&id| capacity_allows(d, id, s, &out.plan, &[]))
                .map(|j| recovering.remove(j))
                .unwrap_or(NONE)
        } else {
            if !d.has(b.name) || d.pos(b.name) != s || d.free_excluded(b.name) {
                continue;
            }
            let Some(j) = recovering.iter().position(|&id| {
                (measured.contains(id) || rank[index].filler || tier(d, id) <= 3)
                    && rank[index].admits(d, id)
                    && capacity::Test::new(d, &out.plan, &[]).available(d, &b, id, &out.plan)
            }) else {
                continue;
            };
            recovering.remove(j)
        };
        if incoming == NONE && !unknown.is_empty() && !priority_only {
            incoming = FREE;
        }
        if incoming == NONE {
            let Some(next) = full.next() else {
                break;
            };
            incoming = if d.has(next) {
                d.obs_mut(next).fallback = room(s);
                next
            } else {
                FREE
            };
        }
        if d.game().is_filler(incoming) {
            incoming = d.game().filler(s);
            if d.at(s) == incoming {
                continue;
            }
        }
        let mut selected = s;
        if vacancies != 0 && !d.plan.isolation.is_empty() && incoming != FREE {
            selected = d
                .beds
                .iter()
                .filter(|bed| {
                    !bed.group
                        && vacancies & (1 << bed.position) != 0
                        && matches!(out.plan.get(bed.position), CURRENT | NONE)
                })
                .min_by_key(|bed| isolation_cost(d, incoming, bed.position, &out.plan))
                .map_or(s, |bed| bed.position);
            if selected != s {
                beds.push(index);
            }
            if !recovering_names.contains(incoming) && d.has(incoming) {
                d.obs_mut(incoming).fallback = room(selected);
            }
        }
        out.plan
            .set(selected, incoming, d.rules.sizes[room(selected)]);
    }
    out
}

#[cfg(test)]
#[test]
fn occupied_beds_use_the_same_recovery_order_as_the_full_list() {
    let mut d = Data::new(std::sync::Arc::new(
        crate::plan::tests::fixture("21trade-3proviso").unwrap(),
    ));
    for (i, &id) in d.order.clone().iter().enumerate() {
        if i % 2 == 0 {
            let obs = d.obs_mut(id);
            obs.stamp = Some(0);
            obs.mood = 7.;
        } else {
            d.estimates.insert(id, (5., d.now));
        }
    }
    let all = candidates(&d, OpSet::default(), OpSet::default());
    let chosen = all.filling[0];
    let mut peers = card_peers(&d, chosen);
    let mut expected: Vec<_> = all
        .filling
        .iter()
        .copied()
        .filter(|&id| id != chosen && d.has(id))
        .map(|id| (id, d.obs(id).stamp))
        .collect();
    peers.sort_unstable();
    expected.sort_unstable();
    assert_eq!(peers, expected);
    let occupied = select(&d, OpSet::default(), OpSet::default(), false);
    assert!(!all.recovering.is_empty() && !all.estimated_recovering.is_empty());
    assert_eq!(occupied.recovering, all.recovering);
    assert_eq!(occupied.estimated_recovering, all.estimated_recovering);
    assert!(occupied.filling.is_empty() && occupied.full.is_empty());
}
