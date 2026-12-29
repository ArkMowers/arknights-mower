//! Cache keys for discrete changes to hourly skill results. A cache belongs to
//! a single run with an immutable catalog, selected skill stages and settings.
use super::*;
use smallvec::SmallVec;

#[derive(Clone, Debug)]
struct Arrangement {
    board: Board,
    kinds: [Kind; ROOMS],
    levels: [u8; ROOMS],
    products: [Product; ROOMS],
}
impl Arrangement {
    fn capture(v: View) -> Self {
        Self {
            board: v.board.clone(),
            kinds: v.layout.kinds,
            levels: v.layout.levels,
            products: v.layout.products,
        }
    }
    fn matches(&self, v: View) -> bool {
        self.board == *v.board
            && self.kinds == v.layout.kinds
            && self.levels == v.layout.levels
            && self.products == v.layout.products
    }
}

/// The roster fixes both the order of workers and which providers have
/// additional mood thresholds. A hit only needs to read their current moods.
#[derive(Clone, Debug, Default)]
struct Activity {
    workers: Vec<(Op, bool)>,
    control_above_twelve: SmallVec<[(Op, bool); 2]>,
    totter: Option<(Op, u8)>,
}
impl Activity {
    fn totter_band(m: f64) -> u8 {
        (((24. - m).max(0.) / 4.).floor() as u8) * 2 + u8::from(m < 12.)
    }
    fn capture(&mut self, v: View) {
        self.workers.clear();
        self.control_above_twelve.clear();
        self.totter = None;
        for (s, op) in v.board.occupied() {
            let r = room(s);
            if dorm(r) {
                continue;
            }
            let m = v.mood[op];
            self.workers.push((op, m <= 0.));
            if r == CENTRAL && matches!(v.provider(op), Provider::Ling | Provider::Dusk) {
                self.control_above_twelve.push((op, m > 12.));
            }
            if r >= OUTPUT && v.provider(op) == Provider::Totter {
                self.totter = Some((op, Self::totter_band(m)));
            }
        }
    }
    fn matches(&self, mood: &[f64]) -> bool {
        self.workers
            .iter()
            .all(|&(op, exhausted)| (mood[op] <= 0.) == exhausted)
            && self
                .control_above_twelve
                .iter()
                .all(|&(op, above)| (mood[op] > 12.) == above)
            && self
                .totter
                .is_none_or(|(op, band)| Self::totter_band(mood[op]) == band)
    }
}

#[derive(Clone, Debug)]
pub(super) struct FacilityCache {
    roster: Arrangement,
    activity: Activity,
    pub global: Global,
}
impl FacilityCache {
    pub fn refresh(cache: &mut Option<Self>, v: View) -> bool {
        let mut activity = if let Some(prev) = cache {
            if prev.roster.matches(v) && prev.activity.matches(v.mood) {
                return false;
            }
            std::mem::take(&mut prev.activity)
        } else {
            Activity {
                workers: Vec::with_capacity(SLOTS - BEDS),
                ..Activity::default()
            }
        };
        activity.capture(v);
        *cache = Some(Self {
            roster: Arrangement::capture(v),
            activity,
            global: Global::derive(v),
        });
        true
    }
}

#[derive(Clone, Debug)]
pub(super) struct FrameCache {
    resources: Option<FacilityCache>,
    revision: u64,
    pub(super) previous: [RoomEval; ROOMS],
    stages: [u64; ROOMS],
    warmup_rooms: u32,
}
impl Default for FrameCache {
    fn default() -> Self {
        Self {
            resources: None,
            revision: 0,
            previous: [RoomEval::default(); ROOMS],
            stages: [0; ROOMS],
            warmup_rooms: 0,
        }
    }
}
impl FrameCache {
    /// The production frame and the side observations use the same roster,
    /// products and mood bands. Even a change that later reverts must advance
    /// the revision between observations.
    pub(super) fn resources(&self) -> Option<(u64, &Global)> {
        Some((self.revision, &self.resources.as_ref()?.global))
    }
    pub fn evaluate(
        &mut self,
        v: View,
        entered: &[f64],
        time: f64,
        jaye_elite0: bool,
        diag: &mut Diagnostics,
    ) -> [RoomEval; ROOMS] {
        let changed = FacilityCache::refresh(&mut self.resources, v);
        let g = &self.resources.as_ref().unwrap().global;
        let mut rooms = if changed {
            self.revision += 1;
            self.warmup_rooms = 0;
            self.previous[RECYCLE] = recycle(v, diag);
            (1u32 << ROOMS) - (1u32 << OUTPUT)
        } else {
            self.warmup_rooms
        };
        // Visit in room order so any newly emitted warnings retain their order.
        while rooms != 0 {
            let r = rooms.trailing_zeros() as usize;
            rooms &= rooms - 1;
            let mut phase = 0u64;
            for (i, op) in v.awake(r).enumerate() {
                if let Some(&peak) = v.book.boundaries(op).last() {
                    let elapsed = time - entered[op];
                    let stage = if elapsed.is_finite() && elapsed >= 0. {
                        elapsed.floor().min(peak) as u64
                    } else {
                        255
                    };
                    phase |= stage << (8 * i);
                    self.warmup_rooms |= 1 << r;
                }
            }
            if !changed && self.stages[r] == phase {
                continue;
            }
            self.stages[r] = phase;
            self.previous[r] = match v.layout.kinds[r] {
                Kind::Manufacture => manufacture::manufacture(v, g, r, entered, time, diag),
                Kind::Trading => trade::trade(v, g, r, entered, time, jaye_elite0, diag),
                Kind::Power => manufacture::power(v, g, r, entered, time, diag),
                _ => RoomEval::default(),
            };
        }
        self.previous
    }
}

const BEDS: usize = (OUTPUT - DORM) * WIDTH;
#[derive(Default, Clone, Copy, Debug, PartialEq, Eq)]
struct Bed {
    slot: Slot,
    version: u32,
    confirmed: Op,
}

#[derive(Default, Clone, Copy, Debug, PartialEq, Eq)]
struct Bands {
    exhausted: u128,
    full_hunters: u32,
    control_boundary: u16,
    full: u32,
    tired: u32,
    fatigue: u32,
    beds: [Bed; BEDS],
}
impl Bands {
    fn capture(v: View, confirmed: &[Op], positions: &[Position], versions: &[u32]) -> Self {
        let mut bands = Self::default();
        for (s, op) in v.board.occupied() {
            let m = v.mood[op];
            if !dorm(room(s)) {
                if m <= 0. {
                    bands.exhausted |= 1 << s;
                }
                if room(s) == CENTRAL && matches!(v.provider(op), Provider::Ling | Provider::Dusk) {
                    let side = u16::from(m > 12.) + 2 * u16::from((m - 12.).abs() < EPS);
                    bands.control_boundary |= side << (2 * s);
                }
                continue;
            }
            if v.game.is_filler(op) {
                continue;
            }
            let i = s - slot(DORM, 0);
            let bit = 1 << i;
            if m >= 24. - EPS {
                bands.full |= bit;
                if v.tag(op, Abyssal) {
                    bands.full_hunters |= bit;
                }
            }
            // Recovery moves upwards. Match the directional adjustment in
            // morale::physical even for values just below the threshold.
            if m <= 18. && (m - 18.).abs() >= EPS {
                bands.tired |= bit;
            }
            if m <= 20. && (m - 20.).abs() >= EPS {
                bands.fatigue |= bit;
            }
            bands.beds[i] = Bed {
                slot: positions[op].slot(),
                version: versions[op],
                confirmed: confirmed.get(op).copied().unwrap_or(NONE),
            };
        }
        bands
    }
}

// Only a real rate change needs a directionally adjusted mood column.
// The clock still visits every threshold, including production-only ones.
fn threshold_slots(v: View) -> u128 {
    v.board.occupied().fold(0, |mask, (s, op)| {
        if THRESHOLDS.iter().any(|t| (v.mood[op] - t).abs() < EPS) {
            mask | (1 << s)
        } else {
            mask
        }
    })
}
#[derive(Clone, Debug)]
pub(super) struct RateCache {
    roster: Arrangement,
    bands: Bands,
    pub reselect: bool,
}

pub(super) enum Update {
    Reuse,
    Refresh {
        work: bool,
        thresholds: u128,
        auxiliary: bool,
    },
}
impl RateCache {
    pub fn refresh(
        cache: &mut Option<Self>,
        v: View,
        confirmed: &[Op],
        positions: &[Position],
        versions: &[u32],
    ) -> Update {
        let mut auxiliary = false;
        let bands = Bands::capture(v, confirmed, positions, versions);
        if let Some(prev) = cache
            && prev.roster.matches(v)
        {
            if !prev.reselect && prev.bands == bands {
                return Update::Reuse;
            }
            // Only workplace activity, full resting hunters and the control
            // pair's direction at 12 affect work rates on a fixed layout.
            let work = prev.bands.exhausted != bands.exhausted
                || prev.bands.full_hunters != bands.full_hunters
                || prev.bands.control_boundary != bands.control_boundary;
            prev.bands = bands;
            prev.reselect = false;
            if !work {
                return Update::Refresh {
                    work: false,
                    thresholds: threshold_slots(v),
                    auxiliary,
                };
            }
        } else {
            // Each passive occupancy warning belongs to a room and operator.
            // A change elsewhere cannot introduce a new warning here.
            auxiliary = cache.as_ref().is_none_or(|prev| {
                [FACTORY, TRAIN].into_iter().any(|r| {
                    let range = slot(r, 0)..slot(r + 1, 0);
                    prev.roster.board.slots[range.clone()] != v.board.slots[range]
                })
            });
            *cache = Some(Self {
                roster: Arrangement::capture(v),
                bands,
                reselect: false,
            });
        }
        Update::Refresh {
            work: true,
            thresholds: threshold_slots(v),
            auxiliary,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn production_reuses_only_the_same_activity_and_checks_sparse_warmups() {
        let game = GameData::bundled().unwrap();
        let book = SkillBook::new(&game);
        let [ling, dusk, totter, fang, aroma, mechanic] =
            ["令", "夕", "铅踝", "芬", "阿罗玛", "机械师"].map(|name| game.lookup(name).unwrap());
        let mut board = Board::default();
        let mut layout = Layout::default();
        layout.kinds[CENTRAL] = Kind::Central;
        layout.kinds[DORM] = Kind::Dormitory;
        board.slots[slot(CENTRAL, 0)] = ling;
        board.slots[slot(CENTRAL, 4)] = dusk;
        board.slots[slot(DORM, 0)] = fang;
        for (r, op) in [(OUTPUT, aroma), (OUTPUT + 1, totter), (ROOMS - 1, mechanic)] {
            layout.kinds[r] = Kind::Manufacture;
            board.products[r] = Product::Exp;
            board.slots[slot(r, 0)] = op;
        }
        let mut cache = FrameCache::default();
        let mut mood = vec![24.; game.len()];
        let mut entered = vec![0.; game.len()];
        let mut check = |board: &Board, mood: &[f64], entered: &[f64], time, changed| {
            let v = View {
                book: &book,
                game: &game,
                layout: &layout,
                board,
                mood,
            };
            let revision = cache.revision;
            let mut diag = Diagnostics::default();
            let actual = cache.evaluate(v, entered, time, false, &mut diag);
            assert_eq!(cache.revision, revision + u64::from(changed));
            let mut fresh = Diagnostics::default();
            assert_eq!(
                actual,
                FrameCache::default().evaluate(v, entered, time, false, &mut fresh)
            );
            if changed {
                assert_eq!(diag.0, fresh.0);
            }
        };
        check(&board, &mood, &entered, 0., true);
        for time in [1. - EPS, 1., 11., 12., 15.] {
            check(&board, &mood, &entered, time, false);
        }
        entered[mechanic] = 15.;
        entered[aroma] = f64::NAN;
        check(&board, &mood, &entered, 15., false);
        for (op, value, changed) in [
            (fang, 0., false),
            (ling, 12. + EPS, false),
            (ling, 12., true),
            (dusk, 12., true),
            (totter, 20. + EPS, false),
            (totter, 20., true),
            (totter, 12., true),
            (totter, 12. - EPS, true),
            (mechanic, 0., true),
            (mechanic, EPS, true),
        ] {
            mood[op] = value;
            check(&board, &mood, &entered, 15., changed);
        }
        for _ in 0..2 {
            board.slots.swap(slot(OUTPUT + 1, 0), slot(DORM, 0));
            check(&board, &mood, &entered, 15., true);
            mood[totter] -= 4.;
            check(
                &board,
                &mood,
                &entered,
                15.,
                board.slots[slot(OUTPUT + 1, 0)] == totter,
            );
        }
    }
}
