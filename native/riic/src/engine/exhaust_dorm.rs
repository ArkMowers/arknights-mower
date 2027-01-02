//! A return can run before an exhaust admission starts, even while the
//! admission awaits evidence. Its optional bed moves then describe previous
//! sleepers. Only the generated proposal can be rebuilt on a projection.
use super::{Simulation, T, Task, preflight::members};
use crate::{
    arrangement::Arrangement,
    model::*,
    scheduler::{data::Data, ordinary},
};

use crate::scheduler::task::DormProposal;

// A retry can share a preview with other unstarted ordinary departures.
// Their proposed beds are not committed. The full preview still checks
// the pending tasks and any active reservations before moving anyone.
fn owns_arrangement(t: &Task, retry: bool) -> bool {
    if retry && t.retains() && t.coordination && generated(t) {
        return false;
    }
    t.retains()
        || t.started
        || t.backup_active
        || t.locked
        || t.explicit != 0
        || !t.recovery_restore.is_empty()
        || !t.urgent_names.is_empty()
        || t.urgent_slots != 0
        || t.kind == T::Off && !t.plan.is_empty()
}

fn generated(t: &Task) -> bool {
    t.kind == T::Off
        && !t.requests.is_empty()
        && !t.exhaust_support
        && !t.started
        && !t.backup_active
        && !t.locked
        && t.explicit == 0
        && t.request.is_none()
        && t.intent.is_none()
        && t.conditions.is_none()
        && t.recovery_restore.is_empty()
        && t.urgent_requests.is_empty()
        && t.urgent_names.is_empty()
        && t.urgent_slots == 0
        && t.retry_room.is_none()
        && t.retry_due.is_none()
        && !t.strict
}

impl DormProposal {
    pub(super) fn capture(d: &Data, t: &Task, group: &[Op]) -> Option<Box<Self>> {
        if !generated(t) || t.coordination || t.retains() {
            return None;
        }
        let sleepers: Vec<_> = t
            .plan
            .cells()
            .filter_map(|(s, n)| {
                (dorm(room(s)) && d.has(n) && !group.contains(&n) && d.resting(n)).then_some(n)
            })
            .collect();
        (!sleepers.is_empty()).then(|| {
            Box::new(Self {
                plan: t.plan.clone(),
                origins: t.requests.clone(),
                members: group.to_vec(),
                sleepers,
            })
        })
    }

    fn stale(&self, d: &Data, t: &Task) -> bool {
        generated(t)
            && !t.coordination
            && t.failure.is_none()
            && t.plan == self.plan
            && t.requests == self.origins
            && self.sleepers.iter().any(|&n| d.has(n) && d.working(n))
            && self.members == members(d, &t.requests)
    }

    fn compatible(&self, d: &Data, fresh: &Arrangement) -> bool {
        // A new cover, a missing requested admission or an unrelated worker
        // leaving a post would require a different task.
        let work = |(r, _): &(Room, &[Op])| !dorm(*r);
        self.plan.rows().filter(work).eq(fresh.rows().filter(work))
            && self.members.iter().all(|n| {
                self.plan.cells().any(|(s, id)| dorm(room(s)) && id == *n)
                    == fresh.cells().any(|(s, id)| dorm(room(s)) && id == *n)
            })
            && fresh.cells().all(|(s, n)| {
                !dorm(room(s))
                    || matches!(n, CURRENT | FREE | NONE)
                    || self.members.contains(&n)
                    || d.has(n) && d.resting(n)
            })
    }
}

impl Simulation {
    pub(super) fn refresh_exhaust_dorm(&mut self, t: &mut Task) -> Option<Task> {
        let saved = t.dorm_proposal.as_ref()?;
        if !saved.stale(&self.data, t)
            || self
                .owners()
                .any(|q| q.id != t.id && owns_arrangement(q, t.retained))
        {
            return None;
        }
        let result = self.with_options(Some(t), |d, _, o| {
            ordinary::support_admission(
                d,
                &t.requests,
                &ordinary::Options {
                    urgent: true,
                    on_blocked: None,
                    ..*o
                },
            )
            .filter(|candidate| {
                candidate.cells().all(|(s, n)| {
                    n == CURRENT
                        || (o.slots & (1 << s) == 0
                            && !o.names.contains(n)
                            && !o.names.contains(d.at(s)))
                })
            })
        });
        let plan = result.filter(|p| saved.compatible(&self.data, p))?;
        let original = t.clone();
        t.plan = plan;
        self.update_task(t);
        Some(original)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Detail, Engine};
    use serde_json::json;

    #[test]
    fn only_refresh_generated_dorm_moves_before_commit() {
        let plan = Engine::load_game_data(&[]).unwrap().compile(
            json!({"plan1":{"room_3_3":{"name":"发电站","plans":[]},
            "central":{"plans":[{"agent":"芬","replacement":["香草"]},{"agent":"克洛丝","replacement":["米格鲁"]}]},
            "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"}]}}}),
            json!({"operatorMode":"maximum","inventorySource":"manual","weightMode":"custom","warmupDays":0,"sampleDays":1,"expectationMode":true}),
        ).unwrap();
        let mut sim = Simulation::new(plan, Detail::Score).unwrap();
        sim.observe_initial();
        sim.queue.clear();
        let d = &mut sim.data;
        let (home, other) = (slot(CENTRAL, 0), slot(CENTRAL, 1));
        let (a, b) = (d.rules.primary[home], d.rules.primary[other]);
        let cover = d.replacements(a)[0];
        d.set_position(b, slot(DORM, 0));
        let mut t = Task::new(T::Off, 0);
        t.requests.push(a);
        t.plan.set(home, cover, 2);
        t.plan.set(slot(DORM, 1), b, 2);
        t.plan.set(slot(DORM, 0), a, 2);
        let saved = DormProposal::capture(d, &t, &[a]).unwrap();
        assert!(!saved.stale(d, &t));
        d.set_position(b, other);
        assert!(saved.stale(d, &t));
        assert!(!saved.compatible(d, &t.plan));
        let mut fresh = t.plan.clone();
        fresh.set(slot(DORM, 1), CURRENT, 2);
        assert!(saved.compatible(d, &fresh));
        let mut lost = fresh.clone();
        lost.set(slot(DORM, 0), CURRENT, 2);
        assert!(!saved.compatible(d, &lost));
        let mut wrong = fresh.clone();
        wrong.set(home, b, 2);
        assert!(!saved.compatible(d, &wrong));
        for change in 0..9 {
            let mut w = t.clone();
            match change {
                0 => w.started = true,
                1 => w.locked = true,
                2 => w.failure = Some(Default::default()),
                3 => w.backup_active = true,
                4 => w.explicit = 1,
                5 => w.recovery_restore.push(a),
                6 => w.retry_due = Some(0),
                7 => w.plan = fresh.clone(),
                _ => w.requests.push(b),
            }
            assert!(!saved.stale(d, &w));
        }
        let mut competitor = Task::new(T::Correction, 0);
        competitor.explicit = 1 << slot(DORM, 0);
        t.dorm_proposal = Some(saved.clone());
        sim.queue.extend([t.clone(), competitor]);
        assert!(sim.refresh_exhaust_dorm(&mut t).is_none());
        assert_eq!(t.plan, saved.plan);
        assert!(t.dorm_proposal.is_some());
        t.retained = true;
        assert!(sim.refresh_exhaust_dorm(&mut t).is_none());
        assert_eq!(t.plan, saved.plan);
        sim.queue.pop();

        let mut pending = Task::new(T::Off, 1);
        pending.requests.push(b);
        pending.coordination = true;
        pending.retained = true;
        pending.plan.set(slot(DORM, 0), b, 2);
        assert!(owns_arrangement(&pending, false));
        assert!(!owns_arrangement(&pending, true));
        sim.queue.push(pending);
        let original = sim.refresh_exhaust_dorm(&mut t).unwrap();
        assert_eq!(original.plan, saved.plan);
        assert_eq!(original.id, t.id);
        assert_eq!(original.time, t.time);
        assert!(t.retained && saved.compatible(&sim.data, &t.plan));
        assert!(!t.plan.contains(b));
        assert_eq!(sim.data.pos(b), other);
    }

    #[test]
    fn return_before_exhaust_releases_no_unrelated_recovered_worker() {
        let plan=Engine::load_game_data(&[]).unwrap().compile(
            serde_json::from_str(include_str!("../../../../ui/src/riic/fixtures/income-21trade-3proviso.json")).unwrap(),
            json!({"operatorMode":"maximum","inventorySource":"manual","finiteInventory":false,"weightMode":"custom","warmupDays":6,"sampleDays":1,"expectationMode":true})
        ).unwrap();
        let mut s = Simulation::new(plan, Detail::Full).unwrap();
        s.run().unwrap();
        let result = s.recorded().unwrap().metadata;
        assert_eq!(result["success"], true);
        assert!(
            !result["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .any(|d| d["code"] == "MOWER_PENDING_TASK_FAILURE")
        );
        let events = result["simulationReport"]["events"].as_array().unwrap();
        let count = |kind: &str| events.iter().filter(|e| e["type"] == kind).count();
        assert_eq!((count("shift-off"), count("shift-on")), (16, 16));
    }
}
