use super::*;
use smallvec::SmallVec;

pub(super) struct Search<'a> {
    original: &'a Data,
    options: Options<'a>,
    members: &'a [Op],
    request: &'a [Op],
    changes: SmallVec<[Group; 4]>,
    required: OpSet,
    protected: OpSet,
    forced: OpSet,
    covers: OpSet,
    pub(super) dependencies: IndexSet<Op>,
}
impl<'a> Search<'a> {
    pub(super) fn new(d: &'a Data, members: &'a [Op], o: &Options<'a>) -> Self {
        let request = o.request_names.unwrap_or(members);
        let changes = d.request_groups(request);
        let mut search = Self {
            original: d,
            options: *o,
            members,
            request,
            changes,
            required: members.iter().copied().collect(),
            protected: d.claims.busy.union(d.claims.reserved).union(o.names),
            forced: coord::forced_covers(d).0,
            covers: OpSet::default(),
            dependencies: IndexSet::new(),
        };
        for &id in members {
            let covers = search.replacements(d, id);
            search.covers.extend(covers);
        }
        search
    }

    fn replacements(&self, d: &Data, id: Op) -> SmallVec<[Op; 8]> {
        let groups = if self.required.contains(id) {
            self.changes.as_slice()
        } else {
            &[]
        };
        coord::cover_list(d, id, groups)
    }

    fn covers(&self, d: &Data, id: Op) -> SmallVec<[Op; 8]> {
        if !d.spec(id).multi() {
            return d.candidate_list(id);
        }
        d.rank_candidates(id, &self.replacements(d, id))
    }

    fn depend(&mut self, d: &Data, id: Op, g: Group) {
        if !self.options.urgent {
            return;
        }
        if g != 0 {
            if self.changes.contains(&g) || !d.group_resting(g) {
                return;
            }
            if let Some(&anchor) = d.rules.members[g]
                .iter()
                .find(|&&n| d.spec(n).anchor() && d.resting(n))
            {
                self.dependencies.insert(anchor);
            }
        } else if d.spec(id).high() && d.resting(id) && !self.required.contains(id) {
            self.dependencies.insert(id);
        }
    }
    fn normalize(&mut self, d: &Data, plan: &mut Arrangement) -> bool {
        let changes = shared::transitions(d, plan);
        if shared::normalize(d, plan, &changes, 0) {
            return true;
        }
        for &id in &d.rules.followers {
            let s = d.spec(id);
            if s.home % WIDTH >= plan.row(room(s.home)).len()
                && !s.bindings.iter().any(|b| changes.contains_key(&b.group))
            {
                continue;
            }
            let groups: SmallVec<[Group; 4]> = shared::active_bindings(d, id, &changes).collect();
            if shared::replacement_iter(d, id, &groups).next().is_none() {
                for g in groups {
                    self.depend(d, id, g);
                }
            }
        }
        false
    }

    fn cover_dependencies(&mut self, d: &Data, id: Op) {
        if !self.options.urgent {
            return;
        }
        let spec = d.spec(id);
        let mut raw = IndexSet::new();
        if spec.multi() {
            for g in coord::resting_groups(d, id, &self.changes) {
                self.depend(d, id, g);
                raw.extend(spec.candidates(g).iter().copied());
            }
        } else {
            raw.extend(d.replacements(id).iter().copied());
        }
        for cover in raw {
            let pos = d.pos(cover);
            if pos == NONE {
                continue;
            }
            let direct = d.rules.primary[pos];
            let owner = if d.has(direct) && direct != cover && !d.working(direct) {
                Some(direct)
            } else {
                coord::recall_owner(d, cover, &self.options)
            };
            if let Some(owner) = owner {
                self.depend(d, owner, d.group(owner));
            }
        }
    }

    fn auto_free(&self, d: &Data, id: Op) -> bool {
        d.spec(id).dorm()
            && d.group(id) != 0
            && id != d.plan.fia
            && self.replacements(d, id).contains(&FREE)
    }

    fn eligible(&self, d: &Data, id: Op, owner: Op, selected: OpSet) -> bool {
        if !d.has(id)
            || self.protected.contains(id)
            || selected.contains(id)
            || d.claims.excluded.contains(id)
            || d.claims.busy.contains(id)
        {
            return false;
        }
        let pos = d.pos(id);
        let here = pos == d.spec(owner).home;
        (!self.forced.contains(id) || here)
            && (!(d.spec(id).high() || self.required.contains(id))
                || coord::primary_replacement(d, owner, id, self.request))
            && (pos == NONE || self.options.slots & (1 << pos) == 0)
            && (here || !d.dorm_replacement(id, pos))
            && (d.spec(owner).dorm() || !d.replacement_exhausted(id, owner))
    }
    fn available(&self, d: &Data, id: Op, owner: Op, selected: OpSet) -> bool {
        self.eligible(d, id, owner, selected)
            && (!d.working(id)
                || d.pos(id) == d.spec(owner).home
                // eligible already checks primary_replacement for all required members.
                || self.required.contains(id) && d.pos(id) == d.spec(id).home)
    }
    fn matching(&self, d: &Data, ordered: &[Op]) -> Option<(Vec<(Op, Op)>, usize)> {
        let rows: SmallVec<[(Op, SmallVec<[Op; 8]>); 8]> = ordered
            .iter()
            .copied()
            .filter(|&id| !self.auto_free(d, id))
            .map(|id| {
                let mut choices = self.covers(d, id);
                choices.retain(|&mut n| self.available(d, n, id, OpSet::default()));
                (id, choices)
            })
            .collect();
        Some((ordered_match(&rows, true)?, rows.len()))
    }

    fn blocked(&self, d: &Data, id: Op) -> bool {
        let worker = d.spec(id);
        let follows = worker.multi()
            && (!worker.independent() || d.pos(id) == NONE && worker.standby())
            && self
                .options
                .request_names
                .is_none_or(|names| !names.contains(&id))
            && (worker.shift_group == 0 || !self.changes.contains(&worker.shift_group))
            && worker
                .bindings
                .iter()
                .any(|b| self.changes.contains(&b.group));
        self.required.contains(id) && !follows
            || self.protected.contains(id)
            || self.options.slots & (1 << worker.home) != 0
            || d.claims.busy.contains(id)
            || d.claims.supporters.contains_key(&id)
            || !coord::recall_ready(d, id)
    }

    fn returning(d: &Data, plan: &Arrangement) -> Vec<Op> {
        d.order
            .iter()
            .copied()
            .filter(|&id| {
                let s = d.spec(id).home;
                s != NONE && plan.get(s) == id && d.pos(id) != s
            })
            .collect()
    }

    fn recall(
        &mut self,
        d: &mut Data,
        previous: &Arrangement,
        names: &[Op],
    ) -> Option<(Arrangement, Data)> {
        if coord::urgent_blocked(self.original, self.members, self.options.pending_supporters) {
            return None;
        }
        let mut members = IndexSet::new();
        for &name in names {
            let g = d.group(name);
            if g != 0 {
                members.extend(d.rules.members[g].iter().copied());
            } else {
                members.insert(name);
            }
            if d.spec(name).independent()
                && shared::has_resting_binding(d, name, &Transitions::new())
            {
                return None;
            }
        }
        let mut trial = previous.clone();
        for &id in &members {
            let op = d.spec(id);
            let pos = d.pos(id);
            if d.working(id) && room(pos) != room(op.home) {
                let owner = d.rules.primary[pos];
                if !members.contains(&owner) || !shared::same_primary(d, owner, id, None) {
                    return None;
                }
            }
            if op.independent()
                && (!names.contains(&id) || shared::has_resting_binding(d, id, &Transitions::new()))
            {
                continue;
            }
            if pos != op.home {
                if !op.high() {
                    return None;
                }
                trial.set(op.home, id, d.rules.sizes[room(op.home)]);
            }
        }
        if !self.normalize(d, &mut trial) {
            return None;
        }
        let returning = Self::returning(d, &trial);
        if returning.iter().any(|&id| self.blocked(d, id)) {
            return None;
        }
        dorm::rebalance_closing(d, &mut trial, &returning, true);
        if !self.normalize(d, &mut trial) {
            return None;
        }
        let recalled: OpSet = Self::returning(d, &trial).into_iter().collect();
        if recalled.ids().any(|id| self.blocked(d, id))
            || !self.options.urgent
                && !coord::mood_admissible(self.original, recalled, self.members, self.request)
        {
            return None;
        }
        let projected = self.original.project(&[&trial], &Transitions::new());
        if d.order.iter().any(|&id| {
            d.spec(id).high()
                && d.resting(id)
                && projected.pos(id) == NONE
                && !recalled.contains(id)
        }) {
            return None;
        }
        if !self.options.urgent
            && outcome(
                self.original,
                &trial,
                self.members,
                &self.options,
                Some(&projected),
            ) == Some(false)
        {
            return None;
        }
        Some((trial, projected))
    }

    pub(super) fn attempt(&mut self, seeds: &[Op]) -> Option<Arrangement> {
        let original = self.original;
        let mut plan = coord::handoff(original, self.members, &self.options).unwrap_or_default();
        let mut d = original.project(&[&plan], &Transitions::new());
        if !seeds.is_empty() {
            (plan, d) = self.recall(&mut d, &plan, seeds)?;
        }
        let mut ordered = SmallVec::<[Op; 8]>::from_slice(self.members);
        ordered.sort_by(|&a, &b| {
            let key = |id| {
                (
                    d.spec(id).dorm(),
                    !original.rules.fia_targets.contains(&id),
                    matches!(room(d.pos(id)), FACTORY | TRAIN),
                )
            };
            key(a).cmp(&key(b)).then_with(|| {
                (d.current_mood(a) - d.spec(a).lower)
                    .total_cmp(&(d.current_mood(b) - d.spec(b).lower))
            })
        });
        let (mut matched, mut row_count) = self.matching(&d, &ordered)?;
        for &id in &ordered {
            if self.auto_free(&d, id) || matched.iter().any(|&(owner, _)| owner == id) {
                continue;
            }
            let selected: OpSet = matched.iter().map(|&(_, cover)| cover).collect();
            let occupied: SmallVec<[(Op, Op); 8]> = self
                .covers(&d, id)
                .into_iter()
                .filter_map(|cover| {
                    if !self.eligible(&d, cover, id, selected)
                        || !d.working(cover)
                        || room(d.pos(cover)) == TRAIN
                    {
                        return None;
                    }
                    let owner = coord::recall_owner(&d, cover, &self.options)?;
                    (!self.required.contains(owner) && !self.protected.contains(owner))
                        .then_some((cover, owner))
                })
                .collect();
            let mut resolved = false;
            for &(cover, owner) in &occupied {
                let s = d.spec(owner).home;
                if d.at(s) != cover || !self.replacements(&d, owner).contains(&cover) {
                    continue;
                }
                let other = self
                    .covers(&d, owner)
                    .into_iter()
                    .find(|&n| !self.covers.contains(n) && self.available(&d, n, owner, selected));
                let Some(other) = other else {
                    continue;
                };
                plan.set(s, other, d.rules.sizes[room(s)]);
                d = original.project(&[&plan], &Transitions::new());
                resolved = true;
                break;
            }
            if !resolved {
                for &(cover, owner) in &occupied {
                    if let Some((trial, after)) = self.recall(&mut d, &plan, &[owner])
                        && self.available(&after, cover, id, selected)
                    {
                        plan = trial;
                        d = after;
                        resolved = true;
                        break;
                    }
                }
            }
            if !resolved {
                self.cover_dependencies(&d, id);
                return None;
            }
            (matched, row_count) = self.matching(&d, &ordered)?;
            if !matched.iter().any(|&(n, _)| n == id) {
                self.cover_dependencies(&d, id);
                return None;
            }
        }
        // A failed augmentation leaves at least one row unmatched. Matching
        // is refreshed after every successful projection, so a second pass
        // with the same rows cannot turn such a failure into a full match.
        if matched.len() != row_count {
            for &id in &ordered {
                self.cover_dependencies(&d, id);
            }
            return None;
        }
        // Each successful move already projects the complete plan from
        // original. Validate that exact board before trying another recall.
        if outcome(original, &plan, self.members, &self.options, Some(&d)) == Some(true) {
            return Some(plan);
        }
        let mut beds: Vec<_> = d.beds.iter().copied().filter(|b| !b.group).collect();
        beds.sort_by(|a, b| {
            let mood = |id| if d.has(id) { d.obs(id).mood } else { 25. };
            mood(b.name).total_cmp(&mood(a.name))
        });
        for bed in beds {
            let id = bed.name;
            if !d.has(id) {
                continue;
            }
            self.depend(&d, id, d.group(id));
            if !d.spec(id).high()
                || !d.resting(id)
                || bed.time.is_some_and(|t| t < d.now)
                || !d.effective_free(&bed, &[], &[])
            {
                continue;
            }
            let Some((next, after)) = self.recall(&mut d, &plan, &[id]) else {
                continue;
            };
            if next == plan {
                continue;
            }
            plan = next;
            d = after;
            if outcome(original, &plan, self.members, &self.options, Some(&d)) == Some(true) {
                return Some(plan);
            }
        }
        None
    }
}
