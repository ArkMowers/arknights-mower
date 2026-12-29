use super::{
    Arrangement, Bed, CURRENT, Data, FREE, Group, NONE, Op, OpSet, Slot, shared, takeover, tier,
};
use crate::{
    matching::capacity_mask,
    model::{DORM, OUTPUT, slot},
};
use smallvec::SmallVec;

/// mowerDormCapacityTest returns a mask of physical positions. Usable capacity
/// is attached to a binding, not necessarily to the occupant's physical slot.
fn capacity(d: &Data, id: Op, plan: &Arrangement, active: &[Group], inactive: &[Group]) -> u128 {
    if tier(d, id) > 2
        || !d.rules.primary[slot(DORM, 0)..slot(OUTPUT, 0)]
            .iter()
            .any(|&owner| {
                d.has(owner)
                    && d.spec(owner)
                        .bindings
                        .iter()
                        .any(|b| b.candidates.contains(&FREE))
            })
    {
        return u128::MAX;
    }
    let mut moving: OpSet = plan.names().collect();
    moving.insert(id);
    let mut free = 0usize;
    let mut positions = SmallVec::<[(Op, Slot); 16]>::new();
    let mut restricted = SmallVec::<[(Group, u128); 8]>::new();
    for b in d
        .beds
        .iter()
        .filter(|b| !b.group && d.effective_free(b, inactive, active))
    {
        let s = b.position;
        let owner = d.rules.primary[s];
        if owner == FREE {
            free += 1;
        } else if d.has(owner) {
            for binding in d.spec(owner).bindings.iter() {
                let g = binding.group;
                if binding.candidates.contains(&FREE)
                    && !inactive.contains(&g)
                    && (active.contains(&g) || d.group_resting(g))
                {
                    if let Some((_, slots)) = restricted.iter_mut().find(|(key, _)| *key == g) {
                        *slots |= 1 << s;
                    } else {
                        restricted.push((g, 1 << s));
                    }
                }
            }
        }
        let mut occupant = plan.get(s);
        if matches!(occupant, NONE | CURRENT) {
            occupant = d.at(s);
            if moving.contains(occupant) {
                continue;
            }
        }
        if !d.has(occupant) || occupant == owner || tier(d, occupant) > 2 {
            continue;
        }
        // Replacing only one of two observed copies cannot release a resident.
        if let Some((_, old)) = positions.iter_mut().find(|(n, _)| *n == occupant) {
            if *old != s {
                *old = NONE;
            }
        } else {
            positions.push((occupant, s));
        }
    }
    if let Some((_, s)) = positions.iter_mut().find(|(n, _)| *n == id) {
        *s = NONE;
    } else {
        positions.push((id, NONE));
    }
    if free >= positions.len() {
        return u128::MAX;
    }
    let choices: SmallVec<[u128; 16]> = positions
        .iter()
        .map(|&(op, _)| {
            if !d.has(op) || !d.spec(op).high() || d.spec(op).dorm() {
                return 0;
            }
            d.spec(op)
                .bindings
                .iter()
                .filter_map(|b| restricted.iter().find(|(g, _)| *g == b.group))
                .fold(0, |v, &(_, mask)| v | mask)
        })
        .collect();
    // There are at most 20 physical beds and one requester.
    let deletions = capacity_mask(&choices, free).expect("dormitory row limit");
    if deletions == u128::MAX {
        return u128::MAX;
    }
    positions
        .iter()
        .map(|(_, s)| s)
        .enumerate()
        .filter(|&(i, &s)| s != NONE && deletions & (1 << i) != 0)
        .fold(0u128, |mask, (_, &s)| mask | (1 << s))
}

pub(super) struct Test {
    active: SmallVec<[Group; 4]>,
    inactive: SmallVec<[Group; 4]>,
    allowed: Option<u128>,
}
impl Test {
    pub fn new(d: &Data, plan: &Arrangement, active: &[Group]) -> Self {
        let mut changes = d.pending.clone();
        changes.extend(shared::transitions(d, plan));
        changes.extend(active.iter().map(|&g| (g, true)));
        let mut test = Self {
            active: SmallVec::new(),
            inactive: SmallVec::new(),
            allowed: None,
        };
        for (group, resting) in changes {
            if resting {
                test.active.push(group);
            } else {
                test.inactive.push(group);
            }
        }
        test
    }
    pub fn allows(&mut self, d: &Data, id: Op, s: Slot, plan: &Arrangement) -> bool {
        let allowed = *self
            .allowed
            .get_or_insert_with(|| capacity(d, id, plan, &self.active, &self.inactive));
        allowed & (1 << s) != 0
    }
    /// Capacity and reservation checks after resident priority has been
    /// resolved. Each new plan can change which automatic beds are open.
    pub fn available(&mut self, d: &Data, b: &Bed, id: Op, plan: &Arrangement) -> bool {
        let s = b.position;
        if !d.effective_free(b, &self.inactive, &self.active)
            || id != NONE && !self.allows(d, id, s, plan)
        {
            return false;
        }
        if let Some(&held) = d.claims.reserved_beds.get(&s)
            && held != id
            && (id == NONE || !matches!(tier(d, id), 3 | 5 | 6))
        {
            return false;
        }
        true
    }
    pub fn takable(&mut self, d: &Data, b: &Bed, id: Op, plan: &Arrangement) -> bool {
        if !self.available(d, b, id, plan) {
            return false;
        }
        let resident = resident(d, b);
        resident == NONE
            || d.has(resident)
                && !d.free_excluded(resident)
                && d.pos(resident) == b.position
                && id != NONE
                && takeover(d, id, resident)
    }
}

pub(super) fn resident(d: &Data, bed: &Bed) -> Op {
    if bed.name != NONE {
        return bed.name;
    }
    let actual = d.at(bed.position);
    if actual != NONE && d.recovery_bed(bed, actual) {
        actual
    } else {
        NONE
    }
}

/// mowerDormCapacityAllows
pub fn capacity_allows(d: &Data, id: Op, s: Slot, plan: &Arrangement, active: &[Group]) -> bool {
    Test::new(d, plan, active).allows(d, id, s, plan)
}
/// alphaSlotTakable
pub fn slot_takable(d: &Data, b: &Bed, id: Op, active: &[Group], plan: &Arrangement) -> bool {
    Test::new(d, plan, active).takable(d, b, id, plan)
}
