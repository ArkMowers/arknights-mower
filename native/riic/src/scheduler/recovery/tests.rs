use super::*;
use crate::{
    catalog::GameData,
    plan::Plan,
    scheduler::{
        derivation, metadata, retained,
        task::{Failure, T},
    },
};
use serde_json::json;
use std::sync::{Arc, LazyLock};

fn data(group: &str, full: &str, extra: f64) -> Data {
    static GAME: LazyLock<Arc<GameData>> = LazyLock::new(|| Arc::new(GameData::bundled().unwrap()));
    let plan = Plan::compile(
        GAME.clone(),
        json!({
            "plan1":{
                "room_3_3":{"name":"发电站","plans":[]},
                "central":{"plans":[{"agent":"芬","group":group,"replacement":["香草"]},
                                  {"agent":"克洛丝","group":group,"replacement":["米格鲁"]}]},
                "contact":{"plans":[{"agent":"翎羽","replacement":["白雪"]}]},
                "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"}]}
            },
            "conf":{"rest_in_full":full},
            "advanced_settings":{"group_rest_in_full_on_mood_gap":true,
                "group_mood_gap_threshold_minutes":60,"group_mood_gap_max_extra_wait_hours":extra}
        }),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
    )
    .unwrap();
    let mut d = Data::new(Arc::new(plan));
    for &id in d.order.clone().iter() {
        let home = d.spec(id).home;
        d.set_position(id, home);
        d.obs_mut(id).mood = 24.;
        d.obs_mut(id).stamp = Some(0);
    }
    d
}

fn rest(d: &mut Data, index: usize, due: i64) -> Op {
    let id = d.rules.primary[index];
    let cover = d.replacements(id)[0];
    let s = slot(DORM, index);
    d.set_position(id, s);
    d.set_position(cover, index);
    d.obs_mut(id).mood = 12.;
    let b = d.bed_index(id).unwrap();
    d.beds[b].name = id;
    d.beds[b].time = Some(due);
    let g = d.group(id);
    if g != 0 {
        d.shifts.insert(g, true);
    }
    id
}

#[test]
fn ordinary_group_uses_a_valid_timer_before_repeating_a_return() {
    let mut d = data("G", "", 1.);
    let a = rest(&mut d, 0, 0);
    let b = rest(&mut d, 1, HOUR);
    let g = d.group(a);
    let due = |state: &Data| {
        let mut trial = state.clone();
        metadata::returns(&mut trial, &[], Default::default(), 0)
            .into_iter()
            .find(|t| t.plan.get(0) == a && t.plan.get(1) == b)
            .unwrap()
            .time
    };
    d.obs_mut(a).mood = 24.;
    assert_eq!(due(&d), HOUR - 8 * MINUTE);
    d.obs_mut(b).mood = 22.;
    assert!(due(&d) <= 0);

    d.obs_mut(b).mood = 12.;
    d.obs_mut(a).mood = 23.6;
    d.beds[0].time = Some(7 * MINUTE);
    d.last_return.insert(g, -MINUTE - 1);
    assert!(due(&d) <= 0);
    d.last_return.insert(g, -MINUTE);
    assert_eq!(due(&d), 7 * MINUTE);
    d.beds[1].time = None;
    assert!(due(&d) <= 0);
}

#[test]
fn full_members_do_not_lose_explicit_deadlines_to_the_gap_cap() {
    let mut d = data("G", "克洛丝", 1.);
    let a = rest(&mut d, 0, HOUR);
    let b = rest(&mut d, 1, 5 * HOUR);
    let g = d.group(a);
    let result = deadline(&mut d, g);
    assert_eq!(result.time, Some(5 * HOUR));
    assert!(result.required.contains(&a) && result.required.contains(&b));
    assert_eq!(d.return_times[&g], HOUR - 8 * MINUTE);
    d.now = 2 * HOUR;
    let result = deadline(&mut d, g);
    assert_eq!(result.required, vec![b]);
    assert_eq!(result.time, Some(5 * HOUR));
    assert_eq!(d.return_times[&g], HOUR - 8 * MINUTE);
    let i = d.bed_index(b).unwrap();
    d.beds[i].time = None;
    assert_eq!(deadline(&mut d, g).time, None);
}

#[test]
fn repeated_deadlines_keep_shared_recovery_evidence_until_members_change() {
    let mut actual = data("G", "克洛丝", 1.);
    let a = rest(&mut actual, 0, HOUR);
    let b = rest(&mut actual, 1, 5 * HOUR);
    let g = actual.group(a);
    let result = deadline(&mut actual, g);
    assert_eq!(result.required, vec![b, a]);
    assert_eq!(actual.full_members[&g], vec![a, b]);
    let mut preview = actual.clone();
    assert_eq!(deadline(&mut preview, g), result);
    copy_group(&mut actual, &preview, g);
    assert!(std::ptr::eq(&*actual.full_members, &*preview.full_members));
    assert!(std::ptr::eq(&*actual.return_times, &*preview.return_times));

    preview.set_position(a, actual.spec(a).home);
    assert_eq!(deadline(&mut preview, g).required, vec![b]);
    assert_eq!(preview.full_members[&g], vec![b]);
    assert_eq!(actual.full_members[&g], vec![a, b]);
    assert!(std::ptr::eq(&*actual.return_times, &*preview.return_times));
    copy_group(&mut actual, &preview, g);
    assert_eq!(actual.full_members[&g], vec![b]);
}

#[test]
fn a_vacated_group_retains_empty_membership_and_its_original_anchor() {
    let mut d = data("G", "", 1.);
    let a = rest(&mut d, 0, HOUR);
    let b = rest(&mut d, 1, 5 * HOUR);
    let g = d.group(a);
    deadline(&mut d, g);
    d.set_position(a, d.spec(a).home);
    d.set_position(b, d.spec(b).home);
    assert!(workers(&d, g).is_empty());
    assert_eq!(deadline(&mut d, g), Deadline::default());
    assert!(d.full_members[&g].is_empty());
    assert_eq!(d.return_times[&g], HOUR - 8 * MINUTE);
}

#[test]
fn group_gap_is_strict_and_metadata_preserves_the_physical_state() {
    for (last, extra, expected) in [
        (2 * HOUR, 0., HOUR - 8 * MINUTE),
        (5 * HOUR, 0., 5 * HOUR),
        (5 * HOUR, 1., 2 * HOUR - 8 * MINUTE),
    ] {
        let mut d = data("G", "", extra);
        let a = rest(&mut d, 0, HOUR);
        let b = rest(&mut d, 1, last);
        let original = d.beds.clone();
        let mut q = vec![];
        for _ in 0..2 {
            let mut trial = d.clone();
            metadata::preview_evidence(&mut trial);
            metadata::plan(&mut d, &mut q).unwrap();
            assert_eq!(*trial.full_members, *d.full_members);
            assert_eq!(*trial.return_times, *d.return_times);
            assert_eq!(trial.idle, d.idle);
            assert_eq!(trial.beds, original);
            let plans = q.iter().filter(|t| t.kind == T::On).collect::<Vec<_>>();
            assert_eq!(plans.len(), 1);
            assert_eq!(plans[0].time, expected);
            assert_eq!(plans[0].plan.row(CENTRAL), &[a, b]);
            assert_eq!(d.beds, original);
            assert_eq!(d.pos(a), slot(DORM, 0));
        }
    }
}

#[test]
fn backup_preview_keeps_recovery_latches_local() {
    let mut d = data("G", "", 1.);
    rest(&mut d, 0, HOUR);
    rest(&mut d, 1, 5 * HOUR);
    let mut q = vec![];
    metadata::preview(&mut d, &mut q).unwrap();
    assert!(
        q.iter()
            .any(|t| t.kind == T::On && t.time == 2 * HOUR - 8 * MINUTE)
    );
    assert!(d.full_members.is_empty() && d.return_times.is_empty());
}

#[test]
fn a_due_timer_is_not_a_confirmed_observation() {
    let mut d = data("", "芬", 0.);
    let id = rest(&mut d, 0, 90 * SECOND);
    assert!(ready(&d, id));
    d.now = 90 * SECOND;
    assert!(!ready(&d, id));
    d.obs_mut(id).mood = 24.;
    d.obs_mut(id).prediction = true;
    assert!(!ready(&d, id));
    d.obs_mut(id).prediction = false;
    assert!(ready(&d, id));
    d.estimates.insert(id, (12., d.now));
    assert!(!ready(&d, id));
}

#[test]
fn pending_return_can_use_its_vacant_clear_slot_only() {
    let mut d = data("", "芬", 0.);
    let id = d.rules.primary[0];
    d.set_position(id, NONE);
    d.obs_mut(id).mood = 12.;
    let mut owner = Task::new(T::On, HOUR);
    let bed = slot(DORM, 1);
    owner.plan.set(0, id, 2);
    owner.plan.set(bed, FREE, 2);
    let required = retained::off_duty_full(&d);
    assert!(required.contains(id));
    assert_eq!(retained::pending_slots(&d, &owner, id, required), 1 << bed);
    owner.started = true;
    assert_eq!(retained::pending_slots(&d, &owner, id, required), 0);
    owner.started = false;
    d.set_position(d.rules.primary[1], bed);
    assert_eq!(retained::pending_slots(&d, &owner, id, required), 0);
}

#[test]
fn a_failed_departure_preserves_the_individual_return_and_another_owners_claim() {
    let mut d = data("", "", 0.);
    let a = rest(&mut d, 0, 2 * HOUR);
    let b = d.rules.primary[1];
    let mut owner = Task::new(T::Off, 20);
    owner.plan.set(slot(DORM, 0), b, 2);
    owner.failure = Some(Arc::new(Failure::default()));
    let mut candidate = Task::new(T::On, 2 * HOUR);
    candidate.plan.set(0, a, 2);
    let admitted = derivation::admit(
        &d,
        std::slice::from_ref(&owner),
        vec![candidate.clone()],
        false,
    );
    assert_eq!(admitted[0].time, candidate.time);
    assert_eq!(admitted[0].plan, candidate.plan);
    assert_eq!(owner.time, 20);
    assert!(owner.failure.is_some());
    let mut other = Task::new(T::Correction, 50);
    other.retained = true;
    other.plan.set(0, b, 2);
    assert!(derivation::admit(&d, &[owner, other], vec![candidate], false).is_empty());
}

#[test]
fn a_failed_handoff_allows_only_the_matching_complete_group_return() {
    let mut d = data("G", "", 0.);
    let a = rest(&mut d, 0, HOUR);
    let b = rest(&mut d, 1, HOUR);
    let requester = d.rules.primary[slot(CONTACT, 0)];
    let mut held = Task::new(T::Correction, -HOUR);
    held.failure = Some(Arc::new(Failure {
        resource: true,
        ..Default::default()
    }));
    held.exhaust_support = true;
    held.coordination = true;
    held.requests.push(requester);
    held.plan.insert(CENTRAL, [a, b]);
    let mut returning = Task::new(T::On, HOUR);
    returning.plan.insert(CENTRAL, [a, b]);
    let admits = |held: &Task, next: &Task| {
        let allowed = derivation::admit(&d, std::slice::from_ref(held), vec![next.clone()], true);
        allowed.len() == 1 && allowed[0].plan == next.plan
    };
    assert!(admits(&held, &returning));
    assert_eq!(held.time, -HOUR);
    assert!(held.failure.is_some());
    let mut partial = returning.clone();
    partial.plan.set(1, CURRENT, 2);
    assert!(!admits(&held, &partial));
    let mut conflict = held.clone();
    conflict.plan.set(1, d.replacements(b)[0], 2);
    assert!(!admits(&conflict, &returning));
    held.started = true;
    assert!(!admits(&held, &returning));
}

#[test]
fn splitting_an_unfinished_group_keeps_its_slots_and_time_together() {
    let mut d = data("G", "芬", 0.);
    let a = rest(&mut d, 0, HOUR);
    let b = rest(&mut d, 1, HOUR);
    let c = d.rules.primary[slot(CONTACT, 0)];
    let mut t = Task::new(T::On, 10);
    t.plan.insert(CENTRAL, [a, b]);
    t.plan.insert(CONTACT, [c]);
    let mut pending = vec![];
    let required = unfinished(&d, &t);
    split(&d, &mut t, &mut pending, required, true);
    assert_eq!(t.plan.row(CENTRAL), &[a, b]);
    assert!(!t.plan.has(CONTACT));
    assert_eq!(pending.len(), 1);
    assert_eq!(pending[0].time, 10);
    assert_eq!(pending[0].plan.row(CONTACT), &[c]);
}

#[test]
fn first_fixture_keeps_the_mechanic_return_at_the_full_deadline() {
    let mut d = Data::new(Arc::new(
        crate::plan::tests::fixture("21trade-3proviso").unwrap(),
    ));
    let n = d.game().resolve("机械师").unwrap();
    let b = d
        .beds
        .iter()
        .position(|b| d.rules.primary[b.position] == FREE)
        .unwrap();
    d.beds[b].name = n;
    d.beds[b].time = Some(3 * HOUR);
    d.set_position(n, d.beds[b].position);
    d.obs_mut(n).stamp = Some(0);
    d.obs_mut(n).mood = 12.;
    let original = d.beds.clone();
    let returns = metadata::returns(&mut d, &[], OpSet::default(), 0);
    assert!(
        returns
            .iter()
            .any(|t| t.kind == T::On && t.time == 3 * HOUR && t.plan.get(d.spec(n).home) == n)
    );
    assert_eq!(d.beds, original);
}
