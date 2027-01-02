use super::*;

static GAME: LazyLock<GameData> = LazyLock::new(|| GameData::bundled().unwrap());

fn release(time: i64, room: Room, index: usize, op: Op) -> Task {
    let mut plan = Arrangement::default();
    plan.set(slot(room, index), FREE, WIDTH);
    Task::release(&GAME, op, time, plan)
}

#[test]
fn a_single_release_follows_the_current_slot_and_resident() {
    let mut t = release(HOUR, DORM, 1, 0);
    t.plan.set(slot(DORM, 1), CURRENT, WIDTH);
    assert!(ordinary_release(&t, &GAME).is_none());
    t.plan.set(slot(DORM, 2), FREE, WIDTH);
    assert_eq!(t.targets(&GAME).get(&0), Some(&slot(DORM, 2)));
    t.metadata = GAME.id(1).to_owned();
    let targets = ordinary_release(&t, &GAME).unwrap();
    assert_eq!(targets.get(&1), Some(&slot(DORM, 2)));
    assert!(!targets.contains_key(&0));
    t.plan.set(slot(DORM, 3), FREE, WIDTH);
    assert!(ordinary_release(&t, &GAME).is_none());
}

#[test]
fn roster_before_order_at_equal_time_without_dorm_work() {
    let mut q = vec![
        Task::new(T::RunOrder, 42),
        Task::new(T::Refresh, 42),
        Task::new(T::Empty, 42),
        Task::new(T::RunOrder, 41),
    ];
    merge_releases(&mut q, 10., &GAME);
    assert_eq!(
        q.iter().map(|t| t.kind).collect::<Vec<_>>(),
        [T::RunOrder, T::Empty, T::RunOrder, T::Refresh]
    );
}

#[test]
fn equal_deadlines_preserve_room_resident_and_order_sequence() {
    let mut q = vec![
        Task::new(T::RunOrder, MINUTE),
        release(MINUTE, DORM + 1, 0, 1),
        release(0, DORM, 3, 3),
        Task::new(T::Refresh, MINUTE),
        release(MINUTE, DORM, 1, 2),
        release(MINUTE, DORM, 0, 0),
    ];
    let ids = [q[5].id, q[1].id, q[0].id, q[3].id];
    for _ in 0..3 {
        merge_releases(&mut q, 10., &GAME);
        assert_eq!(q.iter().map(|t| t.id).collect::<Vec<_>>(), ids);
        assert!(q.iter().all(|t| t.time == MINUTE));
        assert_eq!(q[0].release_start, Some(0));
        assert_eq!(q[1].release_start, Some(MINUTE));
        assert_eq!(
            q[0].targets(&GAME).into_iter().collect::<Vec<_>>(),
            [(3, slot(DORM, 3)), (2, slot(DORM, 1)), (0, slot(DORM, 0))]
        );
        assert_eq!(q[0].metadata, [3, 2, 0].map(|id| GAME.id(id)).join(","));
    }
}

#[test]
fn a_repeated_room_claim_closes_the_entire_batch() {
    for conflict in [release(0, DORM, 1, 0), release(0, DORM, 0, 1)] {
        let mut q = vec![
            release(-MINUTE, DORM + 1, 0, 2),
            conflict,
            release(MINUTE, DORM + 1, 1, 3),
            release(2 * MINUTE, DORM, 0, 0),
        ];
        merge_releases(&mut q, 10., &GAME);
        assert_eq!(
            q.iter().map(|t| t.time).collect::<Vec<_>>(),
            [0, 0, 2 * MINUTE, 2 * MINUTE]
        );
    }
    let mut at_limit = vec![release(0, DORM, 0, 0), release(10 * MINUTE, DORM, 1, 1)];
    merge_releases(&mut at_limit, 10., &GAME);
    assert_eq!(at_limit.len(), 2);
}

#[test]
fn editing_a_trial_does_not_change_its_source_claims_or_plan() {
    let mut q = vec![release(0, DORM, 0, 0), release(MINUTE, DORM, 1, 1)];
    merge_releases(&mut q, 10., &GAME);
    let mut source = q.pop().unwrap();
    source.requests = vec![0, 1];
    source.plan.insert(DORM + 1, [CURRENT, FREE]);
    source.intent = Some(source.plan.clone());
    let mut trial = source.clone();
    assert!(Arc::ptr_eq(
        source.extra.as_ref().unwrap(),
        trial.extra.as_ref().unwrap()
    ));
    trial.remove_release(&GAME, 1);
    trial.requests.pop();
    trial.intent.as_mut().unwrap().remove(DORM);
    assert_eq!(source.requests, [0, 1]);
    assert_eq!(source.plan, *source.intent.as_ref().unwrap());
    assert_eq!(source.targets(&GAME).len(), 2);
    assert_eq!(trial.targets(&GAME).len(), 1);
    assert_eq!(trial.plan.get(slot(DORM, 1)), CURRENT);
    assert_eq!(source.plan.get(slot(DORM, 1)), FREE);
    let mut single = Arrangement::default();
    single.insert(DORM + 1, [CURRENT, FREE]);
    let reduced = trial.intent.as_ref().unwrap();
    assert_eq!(single, *reduced);
    assert_eq!(single.0.cmp(&reduced.0), std::cmp::Ordering::Equal);
}
