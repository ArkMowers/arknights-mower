use super::*;
use crate::{
    plan::tests::fixture,
    scheduler::task::{T, Task},
};
use std::sync::Arc;

fn data() -> Data {
    Data::new(Arc::new(fixture("21trade-3proviso").unwrap()))
}

fn anchors(d: &Data) -> Vec<Op> {
    d.order
        .iter()
        .copied()
        .filter(|&id| d.spec(id).anchor() && d.group(id) != 0 && tier(d, id) != 7)
        .collect()
}

fn free_beds(d: &Data) -> Vec<usize> {
    d.beds
        .iter()
        .enumerate()
        .filter(|(_, b)| !b.group && d.rules.primary[b.position] == FREE)
        .map(|(i, _)| i)
        .collect()
}

fn observe(d: &mut Data, id: Op, mood: f64) {
    let obs = d.obs_mut(id);
    obs.stamp = Some(0);
    obs.mood = mood;
}

fn edit(d: &Data, s: Slot, id: Op) -> Arrangement {
    let mut plan = Arrangement::default();
    plan.set(s, id, d.rules.sizes[room(s)]);
    plan
}

#[test]
fn workaholics_do_not_move_the_average_across_the_rescue_threshold() {
    use serde_json::json;
    let plan = crate::Engine::load_game_data(&[])
        .unwrap()
        .compile(
            json!({
                "conf":{"workaholic":"芬"},
                "plan1":{
                    "room_3_3":{"name":"发电站","plans":[]},
                    "central":{"plans":[{"agent":"芬"},{"agent":"克洛丝","replacement":["香草"]}]},
                    "dormitory_1":{"plans":[{"agent":"Free"}]}
                }
            }),
            json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,
                "expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
        )
        .unwrap();
    let mut d = Data::new(plan);
    let permanent = d.rules.primary[0];
    let rotating = d.rules.primary[1];
    d.set_position(permanent, 0);
    d.set_position(rotating, 1);
    observe(&mut d, rotating, 6.);
    for mood in [24., 0.] {
        observe(&mut d, permanent, mood);
        assert_eq!(average_mood(&d), 0.25);
    }
    d.set_position(rotating, d.beds[0].position);
    assert_eq!(average_mood(&d), 0.);
}

#[test]
fn bed_priority_matches_pairwise_checks_across_different_evidence() {
    let mut d = data();
    let ids = d.order.clone();
    let s = d.beds[free_beds(&d)[0]].position;
    for (i, &id) in ids.iter().enumerate() {
        match i % 6 {
            0 => observe(&mut d, id, 0.),
            1 => observe(&mut d, id, 19.2),
            2 => observe(&mut d, id, 24.),
            3 => {
                d.estimates.insert(id, (24., 0));
            }
            4 => {
                d.estimates.insert(id, (10., 0));
            }
            _ => {}
        }
    }
    for &resident in ids.iter() {
        d.set_position(resident, s);
        let b = tier(&d, resident);
        let priority = Resident::read(&d, resident);
        for &incoming in ids.iter() {
            let a = tier(&d, incoming);
            let qualified = |fraction: f64| {
                d.candidate_mood(incoming).is_some_and(|m| {
                    d.free_excluded(incoming)
                        || if fraction == 1. {
                            m < d.spec(incoming).upper
                        } else {
                            m <= d.spec(incoming).upper * fraction
                        }
                })
            };
            let expected = !full_dynamic(&d, incoming)
                && a != 7
                && b > 2
                && if full_filler(&d, resident) {
                    qualified(1.)
                } else {
                    a < b && b < 7 && (a <= 3 || qualified(0.8))
                };
            assert_eq!(
                priority.admits(&d, incoming),
                expected,
                "{resident} {incoming}"
            );
        }
        d.set_position(resident, NONE);
    }
}

#[test]
fn partial_group_failure_preserves_every_bed() {
    let mut d = data();
    let ids = anchors(&d);
    for &id in &ids[..2] {
        observe(&mut d, id, 0.);
    }
    let i = free_beds(&d)[0];
    let allowed = d.beds[i].position;
    let occupied = !(1u128 << allowed);
    assert_eq!(
        find_slot(&d, ids[0], 0, &[], &Arrangement::default(), occupied),
        Some(i)
    );
    let original = d.beds.clone();
    assert!(
        assign_group(
            &mut d,
            &ids[..2],
            &[],
            &Arrangement::default(),
            occupied,
            &Default::default(),
            &Default::default()
        )
        .is_none()
    );
    assert_eq!(d.beds, original);
}

#[test]
fn only_ordinary_future_release_gives_up_its_slot() {
    let d = data();
    let s = d.beds[free_beds(&d)[0]].position;
    let id = anchors(&d)[0];
    let mut release = Task::new(T::Release, d.now + 1)
        .with_plan(edit(&d, s, FREE))
        .meta(d.game().id(id));
    let claims = |task: &Task| reservations(&d, std::slice::from_ref(task), NONE);
    assert_eq!(claims(&release), (OpSet::default(), 0));
    release.strict = true;
    assert_eq!(claims(&release).1, 1 << s);
    release.strict = false;
    release.time = d.now;
    assert_eq!(claims(&release).1, 1 << s);
    release.time += 1;
    release.retained = true;
    let (reserved, slots) = claims(&release);
    assert_eq!(slots, 1 << s);
    assert!(
        d.rules.members[d.group(id)]
            .iter()
            .all(|&v| reserved.contains(v))
    );
}

#[test]
fn waiting_preserves_the_source_and_the_actual_destination_occupant() {
    let mut d = data();
    let ids = anchors(&d);
    let s = d.beds[free_beds(&d)[0]].position;
    let home = d.spec(ids[0]).home;
    d.set_position(ids[0], home);
    d.set_position(ids[1], s);
    let mut task = Task::new(T::Off, 0).with_plan(edit(&d, s, ids[0]));
    task.retained = true;
    let (names, slots) = waiting_reservations(&d, &[task]);
    assert!(names.contains(ids[0]) && names.contains(ids[1]));
    assert_eq!(slots & (1 << s | 1 << home), 1 << s | 1 << home);
}

#[test]
fn confirmed_admission_beats_a_later_free_placeholder() {
    let mut d = data();
    let id = anchors(&d)[0];
    let i = free_beds(&d)[0];
    let s = d.beds[i].position;
    d.set_position(id, s);
    d.beds[i].name = id;
    observe(&mut d, id, 1.);
    let previous = residents(&d);
    let mut plan = edit(&d, s, FREE);
    let mut tasks = vec![
        Task::new(T::Release, 1)
            .with_plan(plan.clone())
            .meta(d.game().id(id)),
    ];
    let mut trial = d.clone();
    let confirmed = [(s, id)].into_iter().collect();
    assert!(restore_displaced(&mut trial, &previous, &mut plan, &mut tasks, &confirmed).is_empty());
    assert_eq!(tasks.len(), 1);
    assert_eq!(trial.beds[i].name, id);
    let recall = restore_displaced(
        &mut d,
        &previous,
        &mut plan,
        &mut tasks,
        &Default::default(),
    );
    assert!(recall.contains(id));
    assert!(tasks.is_empty());
    assert_eq!(d.beds[i].name, NONE);
    assert_eq!(plan.get(d.spec(id).home), id);
}

#[test]
fn reordered_bed_loses_the_old_timer_while_a_fixed_bed_retains_it() {
    let mut d = data();
    let id = anchors(&d)[0];
    let order = order(&d, &[]);
    let source = *order
        .iter()
        .rev()
        .find(|&&i| d.rules.primary[d.beds[i].position] == FREE)
        .unwrap();
    let dest = *order
        .iter()
        .find(|&&i| d.effective_free(&d.beds[i], &[], &[]))
        .unwrap();
    assert_ne!(source, dest);
    d.set_position(id, d.beds[source].position);
    d.beds[source].name = id;
    d.beds[source].time = Some(42);
    let previous = d.beds.clone();
    rebalance(&mut d, &previous, OpSet::default(), 0, false).unwrap();
    assert_eq!(d.beds[source].time, Some(42));
    let edits = rebalance(&mut d, &previous, OpSet::default(), 0, true).unwrap();
    assert_eq!(edits.get(d.beds[dest].position), id);
    assert_eq!(d.beds[dest].time, None);
    assert_eq!(d.beds[source].name, NONE);
}

#[test]
fn shared_replacements_follow_the_active_bindings() {
    let d = Data::new(Arc::new(fixture("shared-working-swap").unwrap()));
    let id = d.game().lookup("乌尔比安").unwrap();
    let cover = d.game().lookup("娜斯提").unwrap();
    let groups: Vec<_> = d.spec(id).bindings.iter().map(|b| b.group).collect();
    assert_eq!(groups.len(), 3);
    let changes = groups
        .iter()
        .enumerate()
        .map(|(i, &g)| (g, i != 0))
        .collect();
    let active = shared::resting_bindings(&d, id, &changes);
    assert_eq!(active, &groups[1..]);
    assert_eq!(shared::replacements(&d, id, &active), vec![cover]);
    assert!(shared::has_resting_binding(&d, id, &changes));
    let closed = groups.iter().copied().map(|g| (g, false)).collect();
    assert!(!shared::has_resting_binding(&d, id, &closed));
}

#[test]
fn closing_requires_an_automatic_bed_and_its_original_owner() {
    let d = data();
    let s = d.beds.iter().find(|b| b.auto_free).unwrap().position;
    let owner = d.rules.primary[s];
    assert!(closes_beds(&d, &edit(&d, s, owner)));
    for target in [FREE, CURRENT, anchors(&d)[0]] {
        assert!(!closes_beds(&d, &edit(&d, s, target)));
    }
    let plain = d.beds[free_beds(&d)[0]].position;
    assert!(!closes_beds(&d, &edit(&d, plain, owner)));
}

#[test]
fn candidate_order_uses_only_the_current_observations() {
    let mut d = data();
    let ids: Vec<_> = d
        .order
        .iter()
        .copied()
        .filter(|&id| {
            !d.spec(id).high()
                && !d.game().is_filler(id)
                && !d.blacklisted(id)
                && !d.claims.excluded.contains(id)
                && !d.spec(id).limit
                && !d.game().is_runner(id)
        })
        .take(3)
        .collect();
    let [a, b, c] = ids[..] else {
        panic!("three replacements required")
    };
    observe(&mut d, a, 7.);
    observe(&mut d, b, 5.);
    d.estimates.insert(c, (4., d.now));
    let selected = |d: &Data| {
        let list = candidates(d, OpSet::default(), OpSet::default());
        assert!(list.unknown.contains(&c) && list.estimated_recovering.contains(&c));
        list.filling
            .into_iter()
            .filter(|id| ids.contains(id))
            .collect::<Vec<_>>()
    };
    assert_eq!(selected(&d), vec![c, b, a]);
    observe(&mut d, a, 2.);
    assert_eq!(selected(&d), vec![a, c, b]);
}

#[test]
fn temporary_capacity_belongs_only_to_its_resting_group() {
    let mut d = data();
    let automatic = d
        .beds
        .iter()
        .find(|b| !b.group && b.auto_free)
        .unwrap()
        .position;
    let g = d.group(d.rules.primary[automatic]);
    let beds = free_beds(&d);
    let mut unrelated = Vec::new();
    let mut related = Vec::new();
    for id in anchors(&d) {
        observe(&mut d, id, 1.);
        if tier(&d, id) > 2 {
            continue;
        }
        if d.group(id) == g {
            related.push(id);
        } else {
            unrelated.push(id);
        }
    }
    let mut plan = Arrangement::default();
    for (index, &i) in beds.iter().enumerate() {
        let s = d.beds[i].position;
        plan.set(s, unrelated[index], d.rules.sizes[room(s)]);
    }
    let outsider = unrelated[beds.len()];
    assert!(!capacity_allows(&d, outsider, automatic, &plan, &[g]));
    assert!(capacity_allows(
        &d,
        outsider,
        d.beds[beds[0]].position,
        &plan,
        &[g]
    ));
    assert!(capacity_allows(&d, related[0], automatic, &plan, &[g]));
}
