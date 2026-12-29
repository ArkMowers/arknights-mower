use super::*;
use crate::{Detail, Engine};
use serde_json::json;

// A delayed return will move a sleeping replacement into an occupied bed.
// The release is due for the replacement, never for the future bed's resident.
fn fixture(cross_room: bool) -> (Simulation, Task, Op, Slot, Slot) {
    let plan = Engine::load_game_data(&[])
        .unwrap()
        .compile(
            json!({
                "advanced_settings":{"free_room":true},
                "plan1":{
                    "room_3_3":{"name":"发电站","plans":[]},
                    "room_3_2":{"name":"发电站","plans":[]},
                    "central":{"plans":[{"agent":"芬","replacement":["香草","翎羽","红豆"]}]},
                    "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"}]},
                    "dormitory_2":{"plans":[{"agent":"Free"},{"agent":"Free"}]}
                }
            }),
            json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,
            "expectationMode":false,"seed":42,"weightMode":"custom","inventorySource":"manual"}),
        )
        .unwrap();
    let mut sim = Simulation::new(plan, Detail::Score).unwrap();
    sim.observe_initial();
    sim.queue.clear();
    let d = &mut sim.data;
    d.now = 500;
    let owner = d.rules.primary[slot(CENTRAL, 0)];
    let ids = d.replacements(owner).to_vec();
    let (id, other) = (ids[0], ids[1]);
    let actual = slot(DORM, 0);
    let future = slot(DORM + usize::from(cross_room), 1);
    for (n, s, due) in [
        (id, actual, 500),
        (other, future, 5000),
        (ids[2], slot(DORM + 1, 0), 500),
    ] {
        d.set_position(n, s);
        let index = d.bed_index(n).unwrap();
        d.beds[index].name = n;
        d.beds[index].time = Some(due);
        let obs = d.obs_mut(n);
        obs.mood = 24.;
        obs.stamp = Some(500);
        obs.prediction = true;
    }
    let mut pending = Task::new(T::On, 5000);
    pending.plan.set(future, id, 2);
    sim.queue.push(pending);
    let mut release = Task::new(T::Release, 500).meta(d.game().id(id));
    release.plan.set(future, FREE, 2);
    assert!(d.rules.free_room && !d.spec(id).high());
    (sim, release, id, actual, future)
}

#[test]
fn rechecks_the_resident_without_consuming_the_delayed_migration() {
    for cross_room in [false, true] {
        let (mut sim, mut release, id, actual, future) = fixture(cross_room);
        let beds = sim.data.beds.clone();
        let pending = sim.queue[0].clone();
        let original = release.id;
        assert!(!sim.prepare_release(&mut release.clone()).unwrap());
        sim.data.now += 1;
        assert!(sim.prepare_release(&mut release).unwrap());
        assert_eq!((release.id, release.time), (original, 500));
        assert_eq!(release.plan.get(actual), FREE);
        assert_ne!(release.plan.get(future), FREE);
        assert_eq!(release.targets(sim.data.game()).get(&id), Some(&actual));
        assert_eq!(sim.data.beds, beds);
        assert_eq!(sim.queue.len(), 1);
        assert_eq!(sim.queue[0].id, pending.id);
        assert_eq!(sim.queue[0].time, 5000);
        assert_eq!(sim.queue[0].plan, pending.plan);
    }
}

#[test]
fn requires_the_same_recovery_observation_and_an_eligible_pending_move() {
    for changed in 0..13 {
        let (mut sim, mut release, id, _, _) = fixture(true);
        assert!(!sim.prepare_release(&mut release.clone()).unwrap());
        sim.data.now += 1;
        let i = sim.data.bed_index(id).unwrap();
        match changed {
            0 => sim.data.beds[i].time = Some(501),
            1 => sim.data.beds[i].time = Some(900),
            2 => sim.data.beds[i].name = NONE,
            3 => sim.queue.clear(),
            4 => sim.queue[0].retained = true,
            5 => release.strict = true,
            6 => release.locked = true,
            7 => release.retained = true,
            8 => sim.queue[0].locked = true,
            9 => sim.queue[0].started = true,
            10 => sim.queue[0].backup_active = true,
            11 => sim.queue[0].time = sim.data.now,
            _ => sim.queue[0].plan = Arrangement::default(),
        }
        assert!(
            !sim.prepare_release(&mut release).unwrap(),
            "case {changed}"
        );
    }
}

#[test]
fn revalidating_a_merged_release_preserves_the_other_bed_and_work() {
    let (mut sim, mut release, id, actual, future) = fixture(true);
    let beds = sim.data.beds.clone();
    let next = slot(DORM + 1, 0);
    let owner = sim.data.rules.primary[slot(CENTRAL, 0)];
    let other = sim.data.replacements(owner)[2];
    let mut targets = release.targets(sim.data.game());
    targets.insert(other, next);
    release.plan.set(next, FREE, 2);
    release.set_targets(sim.data.game(), targets);
    let mut first = release.clone();
    assert!(sim.prepare_release(&mut first).unwrap());
    assert_eq!(first.plan.get(next), FREE);
    assert_eq!(first.targets(sim.data.game()).get(&id), None);
    sim.data.now += 1;
    assert!(sim.prepare_release(&mut release).unwrap());
    let targets = release.targets(sim.data.game());
    assert_eq!(targets.get(&id), Some(&actual));
    assert_eq!(targets.get(&other), Some(&next));
    assert_eq!(release.plan.get(actual), FREE);
    assert_eq!(release.plan.get(next), FREE);
    assert_ne!(release.plan.get(future), FREE);
    assert_eq!(sim.data.beds, beds);
    assert_eq!(sim.queue.len(), 1);
    assert_eq!(sim.queue[0].plan.get(future), id);
    assert_eq!(sim.queue[0].time, 5000);
}

#[test]
fn an_unrelated_release_breaks_the_repeat() {
    let (mut sim, mut release, _, _, _) = fixture(true);
    let owner = sim.data.rules.primary[slot(CENTRAL, 0)];
    let other = sim.data.replacements(owner)[2];
    let mut standalone = Task::new(T::Release, 500).meta(sim.data.game().id(other));
    standalone.plan.set(slot(DORM + 1, 0), FREE, 2);
    assert!(!sim.prepare_release(&mut release.clone()).unwrap());
    assert!(sim.prepare_release(&mut standalone).unwrap());
    assert!(!sim.prepare_release(&mut release.clone()).unwrap());
    assert!(sim.prepare_release(&mut release).unwrap());
}
