use super::*;
use crate::plan::tests::fixture;

#[test]
fn all_positions_roundtrip_through_the_preview_column() {
    assert_eq!(std::mem::size_of::<Position>(), 1);
    assert_eq!(Position::default().slot(), NONE);
    for slot in (0..SLOTS).chain([NONE]) {
        assert_eq!(Position::new(slot).slot(), slot);
    }
}

#[test]
fn bed_marks_cover_the_entire_mask_and_only_the_mutated_prefix() {
    let d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    let mut beds = Beds::from(vec![d.beds[0]; u64::BITS as usize]);
    assert_eq!(beds.dirty(), u64::MAX);
    beds.settled();
    beds[..0].fill(d.beds[0]);
    assert_eq!(beds.dirty(), 0);
    beds[..3].fill(d.beds[0]);
    assert_eq!(beds.dirty(), 0b111);
    beds[..64].fill(d.beds[0]);
    assert_eq!(beds.dirty(), u64::MAX);
    beds.settled();
    beds.iter_mut().for_each(Bed::reset);
    assert_eq!(beds.dirty(), u64::MAX);
}

#[test]
fn bed_index_keeps_the_first_eligible_binding_in_dorm_order() {
    for name in ["21trade-3proviso", "342-smoke-aroma"] {
        let mut d = Data::new(Arc::new(fixture(name).unwrap()));
        let order = d.order.clone();
        for &id in order.iter() {
            for s in (slot(DORM, 0)..slot(OUTPUT, 0)).chain([0, NONE]) {
                d.set_position(id, s);
                assert_eq!(
                    d.bed_index(id),
                    d.beds
                        .iter()
                        .position(|bed| bed.position == s && d.recovery_bed(bed, id))
                );
            }
        }
    }
}

#[test]
fn rereading_a_resident_keeps_the_shared_bed_and_its_timer_until_a_move() {
    let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    let id = d.game().lookup("令").unwrap();
    let bed = d.beds[0].position;
    assert!(d.update_detail(id, 12., bed, true, false, false));
    d.refresh_timer(id, bed, 4 * HOUR, false);
    let original = d.beds.clone();
    assert!(original[0].time.is_some());
    assert!(!d.update_detail(id, 13., bed, true, false, false));
    assert!(std::ptr::eq(&*d.beds, &*original));
    d.update_detail(id, 13., d.spec(id).home, true, true, false);
    assert_eq!(d.beds[0].name, NONE);
    assert_eq!(d.beds[0].time, None);
    assert_eq!(original[0].name, id);
}

#[test]
fn nested_previews_share_unmodified_columns_and_fork_only_the_changed_page() {
    let mut d = Data::new(Arc::new(fixture("342-smoke-aroma").unwrap()));
    let id = d.order[0];
    d.commit(&Transitions::new());
    let group = d.rules.groups[0];
    d.full_members.insert(group, vec![id]);
    d.return_times.insert(group, HOUR);
    d.estimates.insert(id, (9., 0));
    let empty = Arrangement::default();
    let trial = d.project(&[&empty], &Transitions::new());
    assert!(std::ptr::eq(&*d.positions, &*trial.positions));
    assert!(std::ptr::eq(&*d.versions, &*trial.versions));
    assert!(std::ptr::eq(&*d.beds, &*trial.beds));
    assert!(std::ptr::eq(&*d.observations, &*trial.observations));
    assert!(d.shifts.shares_order(&trial.shifts));
    assert!(std::ptr::eq(&*d.full_members, &*trial.full_members));
    assert!(std::ptr::eq(&*d.return_times, &*trial.return_times));
    assert!(std::ptr::eq(&*d.estimates, &*trial.estimates));

    let mut nested = trial.project(&[], &Transitions::new());
    nested.obs_mut(id).mood = 1.;
    for (i, (old, new)) in trial
        .observations
        .iter()
        .zip(&nested.observations)
        .enumerate()
    {
        assert_eq!(Arc::ptr_eq(old, new), i != id / PAGE);
    }
    assert_ne!(trial.obs(id).mood, nested.obs(id).mood);
    nested.assign_position(id, slot(DORM, 0));
    nested.versions[id] += 1;
    nested.beds[0].time = Some(HOUR);
    nested.commit(&Transitions::from([(group, !trial.group_resting(group))]));
    nested.estimates.shift_remove(&id);
    assert!(nested.full_members.is_empty());
    assert!(nested.return_times.is_empty());
    assert!(nested.estimates.is_empty());
    assert_eq!(trial.full_members[&group], vec![id]);
    assert_eq!(trial.return_times[&group], HOUR);
    assert_eq!(trial.estimates[&id], (9., 0));
    assert_eq!(trial.pos(id), NONE);
    assert_eq!(trial.versions[id], 1);
    assert_eq!(trial.beds[0].time, None);
}

#[test]
fn nested_previews_detach_reservations_together_before_the_first_edit() {
    let mut physical = Data::new(Arc::new(fixture("342-smoke-aroma").unwrap()));
    let [a, b, c] = [physical.order[0], physical.order[1], physical.order[2]];
    let slot = physical.beds[0].position;
    physical.claims_mut().busy.insert(a);
    physical.claims_mut().supporters.insert(a, vec![b]);
    let mut trial = physical.project(&[], &Transitions::new());
    assert!(Arc::ptr_eq(&trial.claims, &physical.claims));
    trial.claims_mut().reserved_beds.insert(slot, b);
    assert!(!Arc::ptr_eq(&trial.claims, &physical.claims));
    assert!(physical.claims.reserved_beds.is_empty());
    let mut inner = trial.project(&[], &Transitions::new());
    assert!(Arc::ptr_eq(&inner.claims, &trial.claims));
    let claims = inner.claims_mut();
    claims.busy.remove(a);
    claims.supporters.get_mut(&a).unwrap().push(c);
    claims.reserved_beds.shift_remove(&slot);
    claims.waiting.insert(c);
    claims.reserved.insert(b);
    claims.extra_blacklist.insert(c);
    assert!(trial.claims.busy.contains(a));
    assert_eq!(trial.claims.supporters[&a], [b]);
    assert_eq!(trial.claims.reserved_beds[&slot], b);
    assert!(!trial.claims.waiting.contains(c));
    assert!(!trial.claims.reserved.contains(b));
    assert!(!trial.claims.extra_blacklist.contains(c));
    assert_eq!(inner.claims.supporters[&a], [b, c]);
    drop(inner);
    drop(trial);
    assert!(Arc::get_mut(&mut physical.claims).is_some());
    assert_eq!(physical.claims.supporters[&a], [b]);
}

#[test]
fn changes_preserve_map_order_on_overwrites_removal_and_nested_merges() {
    let mut changes = Transitions::new();
    let mut expected = IndexMap::new();
    for i in 0..320 {
        let group = (i * 17) % 35;
        let off = i % 4 < 2;
        match i % 6 {
            0 => assert_eq!(changes.shift_remove(&group), expected.shift_remove(&group)),
            1 => {
                changes.insert_if_absent(group, off);
                expected.entry(group).or_insert(off);
            }
            2 => {
                let next = [(group, !off), (group + 128, off), (group, off)];
                changes.extend(Transitions::from(next));
                expected.extend(next);
            }
            _ => assert_eq!(changes.insert(group, off), expected.insert(group, off)),
        }
        assert!(changes.iter().eq(expected.iter()));
        assert_eq!(changes.get(&group), expected.get(&group));
        assert_eq!(changes, changes.clone().into_iter().rev().collect());
    }
    changes.clear();
    assert!(changes.is_empty());
}

#[test]
fn shift_lookup_preserves_order_and_distinguishes_inactive_and_unknown_groups() {
    let mut shifts = ShiftState::default();
    let mut ordered = IndexMap::new();
    for (g, off) in [
        (128, true),
        (2, false),
        (127, true),
        (0, true),
        (127, false),
        (128, false),
    ] {
        assert_eq!(shifts.insert(g, off), ordered.insert(g, off));
        assert!(shifts.iter().eq(ordered.iter()));
        for index in [0, 1, 2, 127, 128, 129] {
            assert_eq!(shifts.get(&index), ordered.get(&index));
        }
    }
    let snapshot = shifts.clone();
    assert_eq!(shifts.take_changed(), u128::MAX);
    shifts.insert(2, false);
    assert_eq!(shifts.take_changed(), 0);
    assert!(snapshot.shares_order(&shifts));
    shifts.insert(2, true);
    assert_eq!(shifts.take_changed(), 1 << 2);
    assert!(snapshot.shares_order(&shifts));
    assert_eq!(snapshot.get(&2), Some(&false));
    assert_eq!(shifts.get(&2), Some(&true));
    shifts.insert(128, true);
    assert_eq!(shifts.take_changed(), u128::MAX);
    assert_eq!(snapshot.get(&128), Some(&false));
    assert_eq!(
        shifts.transitions().into_iter().collect::<Vec<_>>(),
        [(128, true), (2, true), (127, false), (0, true)]
    );
}

#[test]
fn registered_order_selects_the_first_single_occupant_and_last_row_occupant() {
    let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    let (a, b, s) = (d.order[0], d.order[1], slot(CENTRAL, 0));
    d.set_position(b, s);
    d.set_position(a, s);
    assert_eq!(d.at(s), a);
    assert_eq!(d.row(CENTRAL)[0], b);
    let mut trial = d.project(&[], &Transitions::new());
    trial.assign_position(a, NONE);
    assert_eq!(trial.at(s), b);
    assert_eq!(d.at(s), a);
    assert_eq!(trial.at(NONE), NONE);
}

#[test]
fn overlapping_room_reads_follow_registration_across_backup_switches() {
    let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    let (a, b, c) = (d.order[0], d.order[1], d.order[2]);
    let s = slot(CENTRAL, 0);
    for id in [c, a, b] {
        d.set_position(id, s);
    }
    let mut recognized = OpSet::default();
    recognized.insert(b);
    assert_eq!(&d.departures(CENTRAL, &recognized)[..], &[a, c]);
    let active = Selection {
        plans: 33,
        ..Default::default()
    };
    for selection in [active, Selection::default()] {
        d.change_rules(selection).unwrap();
        let expected: Vec<_> = d
            .order
            .iter()
            .copied()
            .filter(|&id| d.pos(id) == s)
            .collect();
        assert_eq!(d.at(s), expected[0]);
        assert_eq!(d.row(CENTRAL)[0], expected[2]);
        assert!(d.occupants(CENTRAL).eq(expected));
    }
    let mut edit = Arrangement::default();
    edit.insert(CENTRAL, [b]);
    let trial = d.project(&[&edit], &Transitions::new());
    assert_eq!([trial.pos(a), trial.pos(b), trial.pos(c)], [NONE, s, NONE]);
    assert_eq!(trial.at(s), b);
    assert_eq!(trial.row(CENTRAL)[0], b);
    assert!(trial.departures(CENTRAL, &recognized).is_empty());
    assert_eq!(d.occupants(CENTRAL).count(), 3);
}

#[test]
fn replay_swaps_beds_before_releasing_a_temporary_resident() {
    let mut d = Data::new(Arc::new(fixture("342-smoke-aroma").unwrap()));
    let (a, b) = (d.order[0], d.order[1]);
    let (left, right) = (slot(DORM, 0), slot(DORM, 1));
    d.set_position(a, left);
    d.set_position(b, right);
    d.temporary.insert(a);
    let mut edit = Arrangement::default();
    edit.insert(DORM, [b, a]);
    let mut trial = d.project(&[&edit], &Transitions::new());
    assert_eq!([trial.at(left), trial.at(right)], [b, a]);
    assert_eq!(trial.versions[a], d.versions[a] + 2);
    assert!(trial.temporary.contains(a));
    edit.insert(DORM, [CURRENT, FREE]);
    trial.project_in_place(&[&edit], &Transitions::new());
    assert_eq!([trial.at(left), trial.at(right)], [b, NONE]);
    assert!(!trial.temporary.contains(a));
    assert_eq!([d.at(left), d.at(right)], [a, b]);
    assert!(d.temporary.contains(a));
}

#[test]
fn repeated_selection_preserves_beds_but_resets_live_claims() {
    let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    let selection = Selection {
        plans: 33,
        ..Default::default()
    };
    d.change_rules(selection).unwrap();
    let id = d.order[0];
    d.beds[0].name = id;
    d.beds[0].time = Some(HOUR);
    d.claims_mut().busy.insert(id);
    d.claims_mut().extra_blacklist.insert(id);
    d.pending.insert(d.rules.groups[0], true);
    d.recovery_version = 3;
    let mut preview = d.clone();
    preview.change_rules(selection).unwrap();
    assert!(std::ptr::eq(&*preview.beds, &*d.beds));
    assert_eq!(preview.beds[0].time, Some(HOUR));
    assert!(preview.pending.is_empty());
    assert!(preview.claims.busy.is_empty());
    assert!(preview.claims.extra_blacklist.is_empty());
    assert_eq!(preview.recovery_version, 0);
    assert!(d.claims.busy.contains(id));
}

#[test]
fn only_the_observed_card_consumes_its_idle_peer_evidence() {
    let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    let (card, peer, changed) = (d.order[0], d.order[1], d.order[2]);
    let bed = slot(DORM, 1);
    d.obs_mut(card).fallback = DORM;
    d.card_peers
        .insert(card, vec![(peer, None), (changed, None)]);
    d.obs_mut(changed).stamp = Some(0);
    let mut trial = d.project(&[], &Transitions::new());
    assert!(std::ptr::eq(&*d.card_peers, &*trial.card_peers));
    trial.set_position(card, slot(CENTRAL, 0));
    assert!(trial.card_peers.is_empty());
    assert!(d.card_peers.contains_key(&card));
    d.update_detail(card, 24., bed, true, false, false);
    assert!(d.card_peers.is_empty());
    assert!(d.idle_checked(peer));
    assert!(!d.idle_checked(changed));
    assert!(!trial.idle_checked(peer));

    d.card_peers.insert(card, vec![(peer, None)]);
    d.refresh_idle(true, Some([peer].into_iter().collect()));
    assert!(d.card_peers.contains_key(&card));
    d.refresh_idle(true, None);
    assert!(d.card_peers.is_empty());
}

#[test]
fn owner_masks_follow_moves_backup_homes_and_isolated_previews() {
    fn check(d: &Data) {
        let mut working = 0;
        let mut idle = 0;
        for &id in &d.rules.owners {
            let bit = 1 << d.spec(id).home;
            if d.pos(id) == NONE {
                idle |= bit;
            } else if d.working(id) {
                working |= bit;
            }
        }
        assert_eq!((d.working_owners, d.idle_owners), (working, idle));
    }
    let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    check(&d);
    for &id in &d.rules.clone().owners {
        d.set_position(id, d.spec(id).home);
    }
    for plans in [0, 33, 0] {
        d.change_rules(Selection {
            plans,
            ..Default::default()
        })
        .unwrap();
        check(&d);
        let mut edit = Arrangement::default();
        edit.insert(CENTRAL, [CURRENT, FREE]);
        edit.insert(DORM, [d.at(0)]);
        let trial = d.project(&[&edit], &Transitions::new());
        check(&trial);
        check(&d);
    }
}

#[test]
fn active_members_match_registration_order_after_each_binding_change() {
    let mut d = Data::new(Arc::new(fixture("342-smoke-aroma").unwrap()));
    let groups = d.rules.groups.clone();
    for &g in &groups {
        for value in [true, false] {
            d.commit(&Transitions::from([(g, value)]));
            for group in std::iter::once(0).chain(groups.iter().copied()) {
                let ordered = d.order.iter().copied().filter(|&id| d.group(id) == group);
                assert!(d.members(group).into_iter().eq(ordered));
            }
        }
    }
}

#[test]
fn mood_preserves_invalid_snapshot_training_and_original_resting_state() {
    let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
    let id = d.game().lookup("令").unwrap();
    let home = d.spec(id).home;
    d.update_detail(id, 10., home, true, true, false);
    d.now = HOUR;
    d.obs_mut(id).depletion = 11.;
    assert!(d.has_mood(id));
    assert_eq!(d.mood(id), 10.);
    d.obs_mut(id).depletion = 1.;
    assert_eq!(d.actual_mood(id), Some((9., 0)));
    let mut trial = d.project(&[], &Transitions::new());
    trial.set_position(id, slot(DORM, 0));
    assert_eq!(trial.actual_mood(id), Some((9., 0)));
    d.set_position(id, slot(DORM, 0));
    assert_eq!(d.actual_mood(id), Some((10., 0)));
    let mut nested = d
        .project(&[], &Transitions::new())
        .project(&[], &Transitions::new());
    nested.set_position(id, home);
    assert_eq!(nested.actual_mood(id), Some((10., 0)));
    d.snapshot = Some((d.now, Arc::new(vec![-1.; d.game().len()])));
    assert!(!d.has_mood(id));
    assert_eq!(d.mood(id), -1.);
    assert_eq!(d.actual_mood(id), None);
    d.set_position(id, slot(TRAIN, 0));
    assert_eq!(d.actual_mood(id), Some((9., 0)));
    d.estimates.insert(id, (11., MINUTE));
    assert_eq!(d.actual_mood(id), Some((11., MINUTE)));
    d.estimates.insert(id, (12., 0));
    assert_eq!(d.actual_mood(id), Some((9., 0)));
}
