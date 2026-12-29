//! Interval observations never advance the scheduler or alter the physical roster.
use super::*;

fn recruitment(v: View, g: &Global) -> Result<f64, String> {
    if v.layout.levels[CONTACT] == 0 || v.board.occupants(CONTACT).next().is_none() {
        return Ok(0.);
    }
    let mut bonus = 0.;
    for op in v.awake(CONTACT) {
        bonus += 5.;
        for (skill, buff) in v.skills(op, CONTACT) {
            bonus += buff.direct.unwrap_or(0.);
            bonus += match skill.buff_id.as_str() {
                "hire_spd_cost&extra[000]" => v.offices() * 10.,
                "hire_spd_dorm&lv[000]" => v.dorm_levels(),
                "hire_spd_dorm&lv[010]" => v.dorm_levels() * 2.,
                "hire_spd_tag[000]" => g.elite_facilities.min(5) as f64 * 4.,
                "hire_spd_cost&char[001]" => {
                    if g.control.has(Support::SilverAsh) {
                        10.
                    } else {
                        0.
                    }
                }
                "hire_spd_blitz[000]" => {
                    let intelligence = if g.control.has(Support::Ash) {
                        v.count(CENTRAL, Rainbow) as f64
                    } else {
                        0.
                    };
                    (intelligence + g.drink) * 5.
                }
                "hire_spd_bd_n1_n1[200]" | "hire_spd_bd_n1_n1[300]" | "hire_spd_bd_n1[000]" => 0.,
                _ if buff.direct.is_some() => 0.,
                _ => {
                    return Err(format!(
                        "尚未支持的办公室技能：{}（{}）",
                        skill.name, skill.buff_id
                    ));
                }
            };
        }
    }
    Ok((1. + bonus / 100.) / 12.)
}

fn clues(v: View, g: &Global, tenure: &[f64; WIDTH]) -> Result<f64, String> {
    let level = v.layout.levels[MEETING];
    if level == 0 || v.board.occupants(MEETING).next().is_none() {
        return Ok(0.);
    }
    let mut bonus = 5.
        + 2. * level as f64
        + match v.dorm_levels() as usize {
            4.. => 15.,
            3 => 10.,
            2 => 5.,
            _ => 0.,
        };
    for (i, op) in v.present(MEETING).enumerate() {
        let record = &v.game.ops[op];
        if v.game
            .owned
            .as_ref()
            .is_some_and(|owned| !owned.contains(&op))
        {
            return Err(format!("缺少会客室干员练度：{}", record.char_id));
        }
        bonus += match record.rarity {
            4 => 2.,
            5 => 4.,
            6 => 5.,
            _ => 0.,
        } + record.elite_phase as f64 * 8.;
        if v.mood[op] <= 0. {
            continue;
        }
        bonus += 5.;
        let another = |tag| v.awake(MEETING).any(|id| id != op && v.tag(id, tag));
        for (skill, buff) in v.skills(op, MEETING) {
            if let Some(value) = buff.curve.value(tenure[i]) {
                bonus += value;
                continue;
            }
            bonus += buff.direct.unwrap_or(0.);
            let text = &skill.description;
            if text.contains("只有自身处于工作状态") {
                if v.awake(MEETING).count() == 1 {
                    bonus += after(text, "搜集速度提升").unwrap_or(0.);
                }
                continue;
            }
            bonus += match skill.buff_id.as_str() {
                "meet_spd&exchange[000]" | "meet_spd&exchange[001]" | "meet_spd&exchange[999]" => {
                    30.
                }
                "meet_spd&cost_char[000]" => {
                    if v.awake(MEETING).any(|id| id != op) {
                        15.
                    } else {
                        0.
                    }
                }
                "meet_spd&bd[100]" => {
                    if v.room_has(MEETING, "char_358_lisa") {
                        30.
                    } else {
                        0.
                    }
                }
                "meet_spd&sami[000]" => {
                    if another(Sami) {
                        5.
                    } else {
                        0.
                    }
                }
                "meet_spd&sami[100]" => {
                    if another(Blacksteel) {
                        15.
                    } else {
                        0.
                    }
                }
                "meet_spd&sami[110]" => {
                    if another(Blacksteel) {
                        20.
                    } else {
                        0.
                    }
                }
                "meet_spd&sami[210]" => {
                    if another(Student) {
                        20.
                    } else {
                        0.
                    }
                }
                "meet_spd&bd[000]" | "meet_spd&bd[010]" => {
                    if v.room_has(MEETING, "char_2012_typhon") {
                        15.
                    } else {
                        0.
                    }
                }
                "meet_spd_ext&P[000]" => {
                    if (DORM..OUTPUT).any(|r| v.room_has(r, "char_300_phenxi")) {
                        10.
                    } else {
                        0.
                    }
                }
                "meet_spd_bd[000]" => {
                    if g.control.has(Support::Ash) {
                        5. * v.count(CENTRAL, Rainbow) as f64
                    } else {
                        0.
                    }
                }
                "meet_spd_bd[001]" => g.cuisine * 2.,
                "meet_spd_bd[002]" => (g.fireworks / 10.).floor(),
                "meet_spd&clue[000]" => v.offices() * 5.,
                "meet_spd_notOwned_P[000]" => {
                    if g.control.has(Support::Orchid) {
                        10.
                    } else {
                        0.
                    }
                }
                _ if buff.direct.is_some()
                    || text.contains("更容易获得")
                    || text.contains("线索倾向")
                    || text
                        .split_once("线索")
                        .is_some_and(|(_, s)| s.contains("概率")) =>
                {
                    0.
                }
                _ => {
                    return Err(format!(
                        "尚未支持的会客室技能：{}（{}）",
                        skill.name, skill.buff_id
                    ));
                }
            };
        }
    }
    Ok(1. + bonus / 100.)
}

#[derive(Clone, Copy, Debug, Default)]
struct Progress {
    total: f64,
    warmup: f64,
}
impl Progress {
    fn count(self, expectation: bool) -> f64 {
        if expectation {
            self.total - self.warmup
        } else {
            (self.total + 1e-9).floor() - (self.warmup + 1e-9).floor()
        }
    }
}

#[derive(Clone, Debug, Default)]
pub struct Observations {
    warmup: f64,
    contact: Progress,
    meeting: Progress,
    recovery: [f64; OUTPUT - DORM],
    bed_hours: [f64; OUTPUT - DORM],
    projected: Vec<f64>,
    targets: Vec<Op>,
    warnings: Diagnostics,
    resource_revision: Option<u64>,
    office_speed: f64,
    clue_speed: Option<f64>,
    filler_bands: Option<u64>,
    filler_rates: [[f64; WIDTH]; OUTPUT - DORM],
    filler_counts: [usize; OUTPUT - DORM],
}

impl Observations {
    pub fn new(warmup_hours: f64) -> Self {
        Self {
            warmup: warmup_hours,
            ..Default::default()
        }
    }
    fn refresh_fillers(&mut self, v: View, g: &Global) {
        self.filler_counts.fill(0);
        if !v.board.slots[slot(DORM, 0)..slot(OUTPUT, 0)]
            .iter()
            .any(|&op| v.game.is_filler(op))
        {
            return;
        }
        self.projected.clear();
        self.projected.extend_from_slice(v.mood);
        self.targets.resize(v.game.len(), NONE);
        for r in DORM..OUTPUT {
            let ids: recovery::Residents = v.board.occupants(r).collect();
            let mut count = 0;
            for &op in &ids {
                if v.game.is_filler(op) {
                    self.projected[op] = 0.;
                    count += 1;
                }
            }
            if count == 0 {
                continue;
            }

            let projected = View {
                mood: &self.projected,
                ..v
            };
            recovery::filler_targets(projected, &ids, &mut self.targets);
            let rates =
                recovery::dorm_rates(projected, g, r, &ids, &self.targets, &mut self.warnings);
            for (i, &op) in ids.iter().enumerate() {
                if v.game.is_filler(op) {
                    self.filler_rates[r - DORM][self.filler_counts[r - DORM]] = rates[i];
                    self.filler_counts[r - DORM] += 1;
                }
            }
        }
    }
    fn fillers(&mut self, v: View, g: &Global, duration: f64) {
        let mut bands = 0u64;
        for &id in &v.board.slots[slot(DORM, 0)..slot(OUTPUT, 0)] {
            let m = if id == NONE || v.game.is_filler(id) {
                0.
            } else {
                v.mood[id]
            };
            bands = (bands << 3)
                | if m <= 0. {
                    0
                } else if m <= 18. {
                    1
                } else if m <= 20. {
                    2
                } else if m < 24. - EPS {
                    3
                } else {
                    4
                };
        }
        if self.filler_bands != Some(bands) {
            self.refresh_fillers(v, g);
            self.filler_bands = Some(bands);
        }
        for (i, &n) in self.filler_counts.iter().enumerate() {
            self.bed_hours[i] += n as f64 * duration;
            for rate in &self.filler_rates[i][..n] {
                self.recovery[i] += rate * duration;
            }
        }
    }

    fn meeting_progress(
        &mut self,
        v: View,
        g: &Global,
        tenure: &mut [f64; WIDTH],
        mut start: f64,
        end: f64,
    ) -> Result<(), String> {
        if let Some(speed) = self.clue_speed {
            if end > start {
                self.meeting.total += speed * (end - start) / 20.;
            }
            return Ok(());
        }
        while start < end {
            let duration = end - start;
            let mut next = f64::INFINITY;
            for (i, op) in v.present(MEETING).enumerate() {
                if v.mood[op] <= 0. {
                    continue;
                }
                for &hour in v.book.boundaries(op) {
                    let delay = hour - tenure[i];
                    if delay > 1e-9 {
                        next = next.min(delay);
                    }
                }
            }
            let split = if next < duration - 1e-9 {
                start + next
            } else {
                end
            };
            let dt = split - start;
            let mid = tenure.map(|hours| hours + dt / 2.);
            self.meeting.total += clues(v, g, &mid)? * dt / 20.;
            for h in tenure.iter_mut() {
                *h += dt;
            }
            start = split;
        }
        Ok(())
    }
    #[allow(clippy::too_many_arguments)]
    /// Call after `SkillState::frame` on the same simulation and interval.
    pub fn observe(
        &mut self,
        state: &SkillState,
        game: &GameData,
        layout: &Layout,
        frame: &Frame<'_>,
        start: f64,
        end: f64,
    ) -> Result<(), String> {
        let book = game.book();
        let v = View {
            book,
            game,
            layout,
            board: frame.board,
            mood: frame.mood,
        };
        let (revision, global) = state
            .frame_cache
            .resources()
            .ok_or("尚未计算当前区间的设施技能")?;
        if self.resource_revision != Some(revision) {
            self.office_speed = recruitment(v, global)?;
            self.clue_speed = if v.awake(MEETING).any(|op| !book.boundaries(op).is_empty()) {
                None
            } else {
                Some(clues(v, global, &[0.; WIDTH])?)
            };
            self.filler_bands = None;
            self.resource_revision = Some(revision);
        }
        let speed = self.office_speed;
        let split = end.min(self.warmup);
        let warm = (split - start).max(0.);
        self.contact.total += speed * warm;
        let mut tenure = [0.; WIDTH];
        for (i, op) in v.present(MEETING).enumerate() {
            tenure[i] = (start - frame.entered[op]).max(0.);
        }
        if start < self.warmup {
            self.contact.warmup = self.contact.total;
            self.meeting_progress(v, global, &mut tenure, start, split)?;
            self.meeting.warmup = self.meeting.total;
        }
        self.contact.total += speed * (end - start - warm);
        let begin = start.max(self.warmup);
        self.meeting_progress(v, global, &mut tenure, begin, end)?;
        if end > begin {
            self.fillers(v, global, end - begin);
        }
        Ok(())
    }
    /// Counts are daily production, including fractional progress in expectation mode.
    pub fn result(&self, observed_hours: f64, expectation: bool) -> Value {
        let days = observed_hours / 24.;
        let rooms:Vec<Value>=(0..OUTPUT-DORM).filter(|&i|self.bed_hours[i]>0.).map(|i|json!({
            "roomId":ROOM_IDS[DORM+i],"total":self.recovery[i],"bedHours":self.bed_hours[i],"daily":self.recovery[i]/days
        })).collect();
        let total = self.recovery.iter().sum::<f64>();
        let warnings: Vec<&str> = self.warnings.0.iter().map(|d| d.message.as_str()).collect();
        json!({"recruitmentCount":self.contact.count(expectation)/days,"clueCount":self.meeting.count(expectation)/days,
        "dormRecovery":{"model":"neutral-filler-recovery-v1","total":total,"daily":total/days,"rooms":rooms,
        "partial":!warnings.is_empty(),"warnings":warnings}})
    }
}
