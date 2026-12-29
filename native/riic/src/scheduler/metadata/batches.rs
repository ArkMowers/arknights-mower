use super::{Data, Group, Op, Protection, Transitions, recovery, requests, shared};
use crate::{
    model::*,
    plan::Priority,
    scheduler::{dorm, ordinary},
};
use smallvec::SmallVec;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Kind {
    Ordinary,
    OnTime,
    Full,
    Release,
}

pub(super) struct Batch {
    pub due: i64,
    pub names: SmallVec<[Op; 3]>,
    pub kind: Kind,
}

pub(super) type Batches = SmallVec<[Batch; 8]>;
pub(super) const RETURN_LEAD: i64 = 8 * MINUTE;

/// Releasing a full resident can immediately activate an explicit return
/// for the group whose ordinary timer was just deferred.
fn release_forces_return(d: &Data, index: usize) -> bool {
    let b = d.beds[index];
    let n = b.name;
    if !d.observed_full(n)
        || !d
            .plan
            .layers
            .iter()
            .enumerate()
            .any(|(i, layer)| d.selection.plans & (1 << i) != 0 && layer.task.get(b.position) == n)
    {
        return false;
    }
    let mut edit = crate::arrangement::Arrangement::default();
    edit.set(b.position, FREE, d.rules.sizes[room(b.position)]);
    let released = d.project(&[&edit], &Transitions::new());
    let Ok(next) = released.select() else {
        return false;
    };
    let added = next.plans & !d.selection.plans;
    d.plan
        .layers
        .iter()
        .enumerate()
        .any(|(i, layer)| added & (1 << i) != 0 && layer.task.get(d.spec(n).home) == n)
}

/// A full bed on admission cannot time a rest. A recent return can also
/// fall within the lead of the next timer. Only suppress an immediate
/// repeat if another occupied bed has a future deadline and a member
/// would still qualify for ordinary rest.
fn ordinary_time(d: &Data, g: Group, clock: usize, due: i64, beds: &[usize]) -> (i64, Kind) {
    let normal = (due, Kind::Ordinary);
    let b = d.beds[clock];
    let obs = d.obs(b.name);
    let spec = d.spec(b.name);
    if due > d.now + RETURN_LEAD || spec.limit || obs.prediction || d.pos(b.name) != b.position {
        return normal;
    }
    let full = due == d.now && obs.stamp == Some(d.now) && obs.mood >= spec.upper;
    let repeated = d.last_return.get(&g).is_some_and(|&time| {
        time >= due - RETURN_LEAD && time <= d.now && obs.stamp.is_some_and(|stamp| stamp >= time)
    });
    if !(full || repeated) || requests::forced(d, g) || ordinary::exhaust_groups(d).contains(&g) {
        return normal;
    }
    let mut next = None;
    let mut needs_rest = false;
    for &i in beds {
        let bed = d.beds[i];
        let Some(time) = bed.time.filter(|&at| at > d.now + RETURN_LEAD) else {
            continue;
        };
        let id = bed.name;
        let s = d.spec(id);
        if !s.anchor() || s.standby() || d.pos(id) != bed.position {
            continue;
        }
        let rank = (s.priority != Priority::High, time);
        next = Some(next.map_or(rank, |old| rank.min(old)));
        needs_rest |= !s.independent()
            && !matches!(room(s.home), FACTORY | TRAIN)
            && !d.claims.busy.contains(id)
            && !d.claims.reserved.contains(id)
            && dorm::tier(d, id) != 7
            && recovery::returning_mood(d, id).is_some_and(|mood| ordinary::rest_due(d, id, mood));
    }
    match next {
        Some(_) if needs_rest && due > d.now => (due, Kind::OnTime),
        Some((_, time)) if needs_rest => (time, Kind::Ordinary),
        _ => normal,
    }
}

// At most twenty physical slots. Preserve the first occurrence of a due
// time, including ties across groups, without building a hash table.
fn add(out: &mut Batches, due: i64, names: &[Op], kind: Kind) {
    if let Some(batch) = out
        .iter_mut()
        .find(|b| b.due == due && kind != Kind::OnTime && b.kind != Kind::OnTime)
    {
        if kind == Kind::Full {
            batch.kind = kind
        }
        batch.names.extend_from_slice(names);
    } else {
        out.push(Batch {
            due,
            names: SmallVec::from_slice(names),
            kind,
        });
    }
}

pub(super) fn waiting_for_binding(d: &Data, n: Op) -> bool {
    d.has(n) && d.spec(n).independent() && shared::has_resting_binding(d, n, &Transitions::new())
}

pub(super) fn sync(actual: &mut Data, d: &Data, g: Group) {
    if d.full_members.contains_key(&g) && d.group_resting(g) && actual.group_resting(g) {
        recovery::copy_group(actual, d, g)
    }
}

type Beds = SmallVec<[usize; 6]>;
type Groups = SmallVec<[(Group, Beds); 8]>;

fn bed_groups(
    actual: Option<&Data>,
    d: &Data,
    p: &Protection,
    mut release: Option<&mut Batches>,
) -> Groups {
    // Only recovery latches change before generation. A bed index remains
    // valid throughout this pass and preserves the observation's original time.
    let mut groups = Groups::new();
    for (index, &b) in d.beds.iter().enumerate() {
        let n = b.name;
        if !d.has(n)
            || !b.group && !d.effective_free(&b, &[], &[])
            || p.names.contains(n)
            || p.groups.contains(&d.group(n))
            || p.slots & (1 << b.position) != 0
        {
            continue;
        }
        let spec = d.spec(n);
        let g = d.group(n);
        let waiting = waiting_for_binding(actual.unwrap_or(d), n);
        if !waiting
            && (!spec.multi() || spec.independent() || spec.shift_group != 0)
            && (g == 0
                || spec.anchor()
                || spec.high()
                    && !spec.workaholic
                    && !spec.dorm()
                    && d.full_members
                        .get(&g)
                        .is_some_and(|members| members.contains(&n)))
        {
            if let Some((_, beds)) = groups.iter_mut().find(|(id, _)| *id == g) {
                beds.push(index)
            } else {
                groups.push((g, smallvec::smallvec![index]))
            }
        }
        if let Some(release) = release.as_deref_mut()
            && !b.group
            && !spec.limit
            && !d.skip_release(n)
        {
            let due = if d.observed_full(n) {
                Some(d.now)
            } else {
                b.time
            };
            if let Some(time) = due {
                add(release, time, &[n], Kind::Release)
            }
        }
    }
    groups
}

pub(super) fn sync_beds(actual: &mut Data, d: &mut Data) {
    let p = Protection::new(d, Default::default(), 0);
    for (g, _) in bed_groups(Some(actual), d, &p, None) {
        if g != 0 && !requests::held(d, g, false) {
            recovery::deadline(d, g);
            sync(actual, d, g);
        }
    }
}

/// Real planning carries active group timers back to the physical scheduler.
/// Forecasts already own the projected state, and never produce idle releases.
pub(super) fn batches(mut actual: Option<&mut Data>, d: &mut Data, p: &Protection) -> Batches {
    let mut release = Batches::new();
    let groups = bed_groups(
        actual.as_deref(),
        d,
        p,
        (actual.is_some() && d.rules.free_room).then_some(&mut release),
    );
    let mut returns = Batches::new();
    for (g, beds) in groups {
        if requests::held(d, g, false) {
            continue;
        }
        let mut primaries: Beds = beds
            .iter()
            .copied()
            .filter(|&i| {
                let spec = d.spec(d.beds[i].name);
                spec.high() && (!spec.multi() || spec.independent() || spec.shift_group != 0)
            })
            .collect();
        if g == 0 {
            for i in primaries {
                let b = &d.beds[i];
                let id = b.name;
                let due = if recovery::mood_complete(d, id) {
                    Some(d.now)
                } else {
                    b.time
                };
                if let Some(time) = due {
                    add(
                        &mut returns,
                        time,
                        &[id],
                        if d.spec(id).rest_full {
                            Kind::Full
                        } else {
                            Kind::Ordinary
                        },
                    );
                }
            }
            continue;
        }
        if primaries
            .iter()
            .any(|&i| d.spec(d.beds[i].name).priority == Priority::High)
        {
            primaries.retain(|i| d.spec(d.beds[*i].name).priority == Priority::High);
        } else {
            primaries.retain(|i| !d.spec(d.beds[*i].name).standby())
        }
        let deadline = recovery::deadline(d, g);
        if let Some(state) = actual.as_deref_mut() {
            sync(state, d, g)
        }
        let (due, kind) = if deadline.strict() {
            if primaries.is_empty() {
                primaries.extend(beds.into_iter().filter(|&i| d.spec(d.beds[i].name).high()))
            }
            (deadline.time, Kind::Full)
        } else if let Some((index, time)) = primaries
            .iter()
            .filter_map(|&i| d.beds[i].time.map(|t| (i, t)))
            .min_by_key(|&(_, t)| t)
        {
            let (due, kind) = ordinary_time(d, g, index, time, &beds);
            if actual.is_some() && time == d.now && due > time && release_forces_return(d, index) {
                for batch in &mut release {
                    batch.names.retain(|&mut n| n != d.beds[index].name);
                }
            }
            (Some(due), kind)
        } else {
            continue;
        };
        if let Some(time) = due {
            let names: SmallVec<[Op; 6]> = primaries.into_iter().map(|i| d.beds[i].name).collect();
            add(&mut returns, time, &names, kind)
        }
    }
    returns.extend(release.into_iter().filter(|batch| !batch.names.is_empty()));
    returns
}
