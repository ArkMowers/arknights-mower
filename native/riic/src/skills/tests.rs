use super::*;
use std::sync::OnceLock;

fn close(actual: f64, expected: f64) {
    assert!(
        (actual - expected).abs() < 1e-11,
        "actual {actual}, expected {expected}"
    );
}

struct Base {
    game: &'static GameData,
    book: &'static SkillBook,
    state: SkillState,
    layout: Layout,
    board: Board,
    mood: Vec<f64>,
    entered: Vec<f64>,
    confirmed: Vec<Op>,
    positions: Vec<Position>,
    versions: Vec<u32>,
    diag: Diagnostics,
}
impl Base {
    fn new() -> Self {
        static DATA: OnceLock<(GameData, SkillBook)> = OnceLock::new();
        let (game, book) = DATA.get_or_init(|| {
            let game = GameData::bundled().unwrap();
            let book = SkillBook::new(&game);
            (game, book)
        });
        Self {
            game,
            book,
            state: SkillState::new(game, false),
            layout: Layout::default(),
            board: Board::default(),
            mood: vec![24.; game.len()],
            entered: vec![0.; game.len()],
            confirmed: vec![NONE; game.len()],
            positions: vec![Position::default(); game.len()],
            versions: vec![0; game.len()],
            diag: Diagnostics::default(),
        }
    }
    fn id(&self, name: &str) -> Op {
        self.game.lookup(name).unwrap()
    }
    fn assign(&mut self, r: Room, kind: Kind, product: Product, names: &[&str]) {
        self.layout.levels[r] = if r == CENTRAL { 5 } else { 3 };
        self.layout.kinds[r] = kind;
        self.board.products[r] = product;
        for i in 0..WIDTH {
            let s = slot(r, i);
            let op = match names.get(i) {
                Some(&"Free") => self.game.filler(s),
                Some(name) => self.id(name),
                None => NONE,
            };
            self.board.slots[s] = op;
            if op != NONE {
                self.positions[op] = Position::new(s);
            }
        }
    }
    fn rates(&mut self) -> Rates {
        self.state
            .rates(
                self.book,
                self.game,
                &self.layout,
                &self.board,
                &self.mood,
                &self.confirmed,
                &self.positions,
                &self.versions,
                &mut self.diag,
            )
            .clone()
    }
    fn frame(&mut self, time: f64) -> [RoomEval; ROOMS] {
        self.state.frame(
            self.book,
            self.game,
            &self.layout,
            &self.board,
            &self.mood,
            &self.entered,
            time,
            &mut self.diag,
        )
    }
    fn observe(&mut self, obs: &mut Observations, start: f64, end: f64) {
        let time = (start + end) / 2.;
        let frame = Frame {
            time,
            eval: &self.frame(time),
            board: &self.board,
            entered: &self.entered,
            mood: &self.mood,
            runners: &self.layout.runners,
            desired: &self.layout.products,
            drone_room: NONE,
        };
        obs.observe(&self.state, self.game, &self.layout, &frame, start, end)
            .unwrap();
    }
}

#[test]
fn rate_refresh_tracks_recovery_thresholds_and_confirmation_versions() {
    let mut b = Base::new();
    b.assign(DORM, Kind::Dormitory, Product::None, &["闪灵", "红豆"]);
    b.assign(CENTRAL, Kind::Central, Product::None, &["芬"]);
    let vigna = b.id("红豆");
    let fang = b.id("芬");
    let refresh = |b: &mut Base| {
        b.state.refresh_rates(
            b.book,
            b.game,
            &b.layout,
            &b.board,
            &b.mood,
            &b.confirmed,
            &b.positions,
            &b.versions,
            &mut b.diag,
        )
    };
    b.mood[vigna] = 18. - 2. * EPS;
    assert!(refresh(&mut b));
    b.mood[fang] = 12.;
    assert!(!refresh(&mut b));
    b.mood[vigna] = 18. - EPS / 2.;
    assert!(refresh(&mut b));
    b.mood[vigna] = 18. + EPS * 2.;
    assert!(!refresh(&mut b));
    b.versions[vigna] += 1;
    assert!(refresh(&mut b));
    b.mood[fang] = 0.;
    assert!(refresh(&mut b));
}

#[test]
fn automatic_recipient_survives_forecast_until_a_position_changes() {
    let mut b = Base::new();
    b.assign(
        DORM,
        Kind::Dormitory,
        Product::None,
        &["闪灵", "芬", "红豆", "菲亚梅塔", "Free"],
    );
    let (shining, fang, vigna, fia) = (b.id("闪灵"), b.id("芬"), b.id("红豆"), b.id("菲亚梅塔"));
    b.mood[fang] = 2.;
    b.mood[vigna] = 8.;
    b.mood[fia] = 0.;
    let rates = b.rates();
    assert_eq!(rates.targets[shining], fang);
    close(rates.recovery[fang], 3.75);
    close(rates.recovery[fia], 2.);
    b.mood[fang] = 10.;
    let projection = b.book.forecast(b.game, &b.layout, &b.board, &b.mood);
    close(projection.recovery[fang], 3.);
    assert!(projection.work[fang].is_nan());
    assert_eq!(b.rates().targets[shining], fang);
    b.versions[fang] += 1;
    assert_eq!(b.rates().targets[shining], vigna);
    b.confirmed[shining] = fang;
    assert_eq!(b.rates().targets[shining], fang);
    b.mood[fang] = 24. - EPS / 2.;
    assert_eq!(b.rates().targets[shining], vigna);
    b.mood[vigna] = 24.;
    assert_eq!(b.rates().targets[shining], NONE);
}

#[test]
fn forecast_keeps_personal_penalties_but_excludes_room_bonuses() {
    let mut b = Base::new();
    b.assign(
        DORM,
        Kind::Dormitory,
        Product::None,
        &["杜林", "菲亚梅塔", "红豆"],
    );
    let projection = b.book.forecast(b.game, &b.layout, &b.board, &b.mood);
    close(projection.recovery[b.id("杜林")], 2.9);
    close(projection.recovery[b.id("菲亚梅塔")], 2.);
    close(projection.recovery[b.id("红豆")], 3.);
}

#[test]
fn moving_a_provider_and_recipient_together_reselects_for_the_new_dorm() {
    let mut b = Base::new();
    b.assign(DORM, Kind::Dormitory, Product::None, &["闪灵", "芬"]);
    b.assign(DORM + 1, Kind::Dormitory, Product::None, &["红豆"]);
    let (shining, fang, vigna) = (b.id("闪灵"), b.id("芬"), b.id("红豆"));
    b.mood[fang] = 12.;
    b.mood[vigna] = 2.;
    assert_eq!(b.rates().targets[shining], fang);
    // The physical move is atomic. Observations catch up one card at a time.
    b.board.slots[slot(DORM, 0)] = NONE;
    b.board.slots[slot(DORM, 1)] = NONE;
    b.board.slots[slot(DORM + 1, 1)] = shining;
    b.board.slots[slot(DORM + 1, 2)] = fang;
    let rates = b.rates();
    assert_eq!(rates.targets[shining], vigna);
    close(rates.recovery[fang], 3.);
    b.confirmed[shining] = fang;
    assert_eq!(b.rates().targets[shining], vigna);
}

#[test]
fn only_unfinished_peer_can_receive_another_single_recovery_skill() {
    let mut b = Base::new();
    b.assign(
        DORM,
        Kind::Dormitory,
        Product::None,
        &["闪灵", "琴柳", "红豆"],
    );
    let (shining, saileach, vigna) = (b.id("闪灵"), b.id("琴柳"), b.id("红豆"));
    b.mood[saileach] = 1.;
    b.mood[vigna] = 12.;
    assert_eq!(b.rates().targets[shining], vigna);
    b.mood[vigna] = 24.;
    assert_eq!(b.rates().targets[shining], saileach);
}

#[test]
fn control_and_dormitory_thresholds_use_the_direction_of_motion() {
    let mut b = Base::new();
    b.assign(CENTRAL, Kind::Central, Product::None, &["令"]);
    b.assign(OUTPUT, Kind::Trading, Product::Money, &["铎铃", "芬"]);
    b.assign(OUTPUT + 1, Kind::Manufacture, Product::Gold, &["迷迭香"]);
    b.assign(DORM, Kind::Dormitory, Product::None, &["刺玫", "红豆"]);
    let (ling, chimes, vigna) = (b.id("令"), b.id("铎铃"), b.id("红豆"));
    b.mood[ling] = 12. + 2. * EPS;
    b.mood[vigna] = 18. - 2. * EPS;
    let rates = b.rates();
    close(rates.work[chimes], 0.78);
    close(rates.recovery[vigna], 3.25);
    close(b.frame(0.)[OUTPUT + 1].efficiency, 103.);
    b.mood[vigna] = 18.;
    b.state.invalidate_rates();
    let rates = b.rates();
    close(rates.work[chimes], 0.78);
    close(rates.recovery[vigna], 3.15);
    b.mood[ling] = 12. + EPS / 2.;
    b.state.invalidate_rates();
    let rates = b.rates();
    close(rates.work[chimes], 0.8);
    close(rates.recovery[vigna], 3.15);
    close(b.frame(0.)[OUTPUT + 1].efficiency, 103.);
    b.mood[ling] = 12.;
    close(b.frame(0.)[OUTPUT + 1].efficiency, 113.);
}

#[test]
fn virtual_power_from_exhausted_platform_changes_manufacturing_and_recovery() {
    let mut b = Base::new();
    b.assign(CENTRAL, Kind::Central, Product::None, &["森蚺"]);
    b.assign(DORM, Kind::Dormitory, Product::None, &["流明", "红豆"]);
    b.assign(
        OUTPUT,
        Kind::Manufacture,
        Product::Gold,
        &["温蒂", "白面鸮", "清流"],
    );
    b.assign(OUTPUT + 1, Kind::Power, Product::None, &["承曦格雷伊"]);
    b.assign(OUTPUT + 2, Kind::Power, Product::None, &["Lancet-2"]);
    b.assign(OUTPUT + 3, Kind::Trading, Product::Money, &[]);
    let (lancet, vigna) = (b.id("Lancet-2"), b.id("红豆"));
    close(b.frame(0.)[OUTPUT].efficiency, 183.);
    close(b.rates().recovery[vigna], 3.35);
    b.mood[lancet] = 0.;
    close(b.frame(0.)[OUTPUT].efficiency, 198.);
    close(b.rates().recovery[vigna], 3.4);
    b.board.products[OUTPUT] = Product::Exp;
    close(b.frame(0.)[OUTPUT].efficiency, 178.);
}

#[test]
fn expired_abyssal_hunter_keeps_the_control_grant_until_leaving() {
    let mut b = Base::new();
    b.assign(CENTRAL, Kind::Central, Product::None, &["歌蕾蒂娅"]);
    b.assign(
        OUTPUT,
        Kind::Manufacture,
        Product::Exp,
        &["幽灵鲨", "斯卡蒂"],
    );
    let (specter, gladiia) = (b.id("幽灵鲨"), b.id("歌蕾蒂娅"));
    b.mood[specter] = 0.;
    close(b.frame(0.)[OUTPUT].efficiency, 141.);
    let initial = b.rates().work[gladiia];
    b.assign(OUTPUT, Kind::Manufacture, Product::Exp, &["斯卡蒂"]);
    b.assign(DORM, Kind::Dormitory, Product::None, &["幽灵鲨"]);
    close(b.frame(0.)[OUTPUT].efficiency, 111.);
    close(b.rates().work[gladiia], initial - 1.);
    b.mood[specter] = 24.;
    close(b.rates().work[gladiia], initial - 1.5);
}

#[test]
fn session_clock_and_warehouse_thresholds_invalidate_cached_efficiency() {
    let mut b = Base::new();
    b.assign(OUTPUT, Kind::Manufacture, Product::Gold, &["阿罗玛"]);
    b.assign(OUTPUT + 1, Kind::Manufacture, Product::Exp, &["机械师"]);
    b.assign(OUTPUT + 2, Kind::Manufacture, Product::Exp, &["铅踝"]);
    b.assign(OUTPUT + 3, Kind::Trading, Product::Money, &["柏喙"]);
    let (aroma, mechanic, totter) = (b.id("阿罗玛"), b.id("机械师"), b.id("铅踝"));
    b.entered[aroma] = 0.125;
    assert_eq!(b.book.boundaries(mechanic), &[12.]);
    assert_eq!(b.book.boundaries(aroma).len(), 10);
    close(b.frame(1.)[OUTPUT].efficiency, 126.);
    let eval = b.frame(1.125);
    close(eval[OUTPUT].efficiency, 128.);
    close(eval[OUTPUT + 1].efficiency, 131.);
    close(eval[OUTPUT + 3].quality_warmup, 0.2);
    close(b.frame(12.0f64.next_down())[OUTPUT + 1].efficiency, 131.);
    close(b.frame(12.)[OUTPUT + 1].efficiency, 141.);
    close(b.frame(12.0f64.next_up())[OUTPUT + 1].efficiency, 141.);
    b.entered[mechanic] = 12.;
    close(b.frame(12.)[OUTPUT + 1].efficiency, 131.);
    b.mood[totter] = 12.;
    let before = b.frame(12.)[OUTPUT + 2];
    close(before.capacity_bonus, 0.);
    b.mood[totter] = 11.99;
    let after = b.frame(12.)[OUTPUT + 2];
    close(after.capacity_bonus, 6.);
    close(after.efficiency, before.efficiency + 10.);
}

#[test]
fn jaye_deducts_after_snowsant_copies_the_third_operator() {
    let mut b = Base::new();
    b.assign(OUTPUT, Kind::Trading, Product::Money, &["孑", "雪雉", "空"]);
    let room = b.frame(0.)[OUTPUT];
    assert_eq!(room.trade_limit, Some(4));
    close(room.efficiency, 179.);
    b.state = SkillState::new(b.game, true);
    let room = b.frame(0.)[OUTPUT];
    assert_eq!(room.trade_limit, Some(10));
    close(room.efficiency, 203.);
    b.assign(
        OUTPUT,
        Kind::Trading,
        Product::Money,
        &["孑", "雪雉", "巫恋"],
    );
    let room = b.frame(0.)[OUTPUT];
    assert_eq!(room.trade_limit, None);
    close(room.efficiency, 193.);
}

#[test]
fn passive_occupancy_warnings_follow_only_the_two_auxiliary_rosters() {
    let mut b = Base::new();
    b.assign(FACTORY, Kind::Factory, Product::None, &["芬"]);
    b.assign(TRAIN, Kind::Train, Product::None, &["闪灵", "令"]);
    b.rates();
    let warnings = b.diag.0.clone();
    assert_eq!(warnings.len(), 3);
    assert!(
        warnings
            .iter()
            .all(|issue| issue.code == "PASSIVE_AUXILIARY_OCCUPANCY")
    );
    b.assign(CENTRAL, Kind::Central, Product::None, &["夕"]);
    b.rates();
    let n = b.id("夕");
    b.mood[n] = 0.;
    b.rates();
    assert_eq!(b.diag.0, warnings);
    b.assign(TRAIN, Kind::Train, Product::None, &["闪灵", "黑"]);
    b.rates();
    b.assign(FACTORY, Kind::Factory, Product::None, &["令"]);
    b.rates();
    assert_eq!(b.diag.0.len(), 5);
    assert_eq!(b.diag.0[..3], warnings);
    assert!(b.diag.0[3].message.starts_with("train / 黑"));
    assert!(b.diag.0[4].message.starts_with("factory / 令"));
}

#[test]
fn threshold_slots_apply_direction_once_across_both_halves_of_the_board() {
    let mut b = Base::new();
    b.assign(CENTRAL, Kind::Central, Product::None, &["令", "夕"]);
    b.assign(DORM, Kind::Dormitory, Product::None, &["闪灵"]);
    b.assign(ROOMS - 1, Kind::Manufacture, Product::Exp, &["铅踝", "芬"]);
    let [ling, dusk, shining, totter, fang] = ["令", "夕", "闪灵", "铅踝", "芬"].map(|n| b.id(n));
    let mut work = vec![0.; b.game.len()];
    work[ling] = 1.;
    work[dusk] = -0.5;
    work[fang] = 1.;
    let mut adjusted = vec![f64::NAN; b.game.len()];
    let mut cache = None;
    for at_boundary in [false, true, false] {
        b.mood.fill(14.);
        if at_boundary {
            b.mood[ling] = 12.;
            b.mood[dusk] = 12. - EPS * 0.5;
            b.mood[shining] = 4.;
            b.mood[totter] = 8.;
            b.mood[fang] = 20.;
        }
        let v = View {
            book: b.book,
            game: b.game,
            layout: &b.layout,
            board: &b.board,
            mood: &b.mood,
        };
        let cache::Update::Refresh { thresholds, .. } =
            cache::RateCache::refresh(&mut cache, v, &b.confirmed, &b.positions, &b.versions)
        else {
            panic!("changed bands must refresh")
        };
        let result = morale::physical(v, &mut work, &mut adjusted, false, thresholds);
        if at_boundary {
            assert_eq!(thresholds.count_ones(), 5);
            assert_eq!(result[ling], b.mood[ling] - 2. * EPS);
            assert_eq!(result[dusk], b.mood[dusk] + 2. * EPS);
            assert_eq!(result[shining], b.mood[shining] + 2. * EPS);
            assert_eq!(result[totter], b.mood[totter]);
            assert_eq!(result[fang], b.mood[fang] - 2. * EPS);
        } else {
            assert_eq!(thresholds, 0);
            assert!(std::ptr::eq(result, b.mood.as_slice()));
        }
    }
}

#[test]
fn gnosis_presence_changes_jaye_before_the_order_limit_unlocks() {
    let mut b = Base::new();
    b.assign(CENTRAL, Kind::Central, Product::None, &["灵知"]);
    b.assign(OUTPUT, Kind::Trading, Product::Money, &["孑", "讯使"]);
    let catalog = std::sync::Arc::new(GameData::bundled().unwrap());
    let gnosis = b.id("灵知");
    for phase in [0, 1, 2] {
        let game = catalog
            .for_settings(&json!({
                "operatorMode":"custom",
                "operatorText":format!("灵知,{phase},1\n孑,0,1\n讯使,0,1")
            }))
            .unwrap();
        let mut state = SkillState::new(&game, false);
        let mut evaluate = |mood: &[f64]| {
            state.frame(
                game.book(),
                &game,
                &b.layout,
                &b.board,
                mood,
                &b.entered,
                0.,
                &mut b.diag,
            )[OUTPUT]
        };
        b.mood[gnosis] = 0.;
        let exhausted = evaluate(&b.mood);
        b.mood[gnosis] = 24.;
        let active = evaluate(&b.mood);
        // Jaye's efficiency uses the six active slots at every phase.
        // Only the unlocked skill grants live slots and reduces efficiency.
        let unlocked = phase == 2;
        assert_eq!(
            active.trade_limit.unwrap(),
            exhausted.trade_limit.unwrap() + if unlocked { 6 } else { 0 }
        );
        assert_eq!(
            active.efficiency,
            exhausted.efficiency + 24. - if unlocked { 15. } else { 0. }
        );
        b.mood[gnosis] = 0.;
        let again = evaluate(&b.mood);
        assert_eq!(again.efficiency, exhausted.efficiency);
        assert_eq!(again.trade_limit, exhausted.trade_limit);
    }
}

#[test]
fn jaye_and_shamare_lose_live_capacity_before_shamare_clears_efficiency() {
    let mut b = Base::new();
    b.assign(OUTPUT, Kind::Trading, Product::Money, &["孑", "巫恋"]);
    b.layout.levels[OUTPUT] = 2;
    let data = std::sync::Arc::new(GameData::bundled().unwrap());
    let shamare = b.id("巫恋");
    for phase in 0..=2 {
        let game = data
            .for_settings(&json!({
                "operatorMode": "custom",
                "operatorText": format!("巫恋,{phase},1\n孑,2,1")
            }))
            .unwrap();
        let mut state = SkillState::new(&game, false);
        let mut evaluate = |mood: &[f64]| {
            state.frame(
                game.book(),
                &game,
                &b.layout,
                &b.board,
                mood,
                &b.entered,
                0.,
                &mut b.diag,
            )[OUTPUT]
        };
        b.mood[shamare] = 24.;
        let room = evaluate(&b.mood);
        assert_eq!(room.trade_limit, None);
        close(room.efficiency, if phase < 2 { 134. } else { 147. });
        b.mood[shamare] = 0.;
        let room = evaluate(&b.mood);
        assert_eq!(room.trade_limit, Some(8));
        close(room.efficiency, 133.);
    }
}

#[test]
fn passive_stations_and_recycle_base_production_survive_exhaustion() {
    let mut b = Base::new();
    b.assign(RECYCLE, Kind::Recycle, Product::None, &["国度", "行铃"]);
    b.assign(FACTORY, Kind::Factory, Product::None, &["特克诺"]);
    b.assign(TRAIN, Kind::Train, Product::None, &["桃金娘"]);
    close(b.frame(0.)[RECYCLE].efficiency, 182.);
    let op = b.id("国度");
    let rates = b.rates();
    close(rates.work[op], 0.9);
    close(rates.work[b.id("特克诺")], 0.);
    close(rates.work[b.id("桃金娘")], 0.);
    assert_eq!(b.diag.0.len(), 2);
    b.mood[op] = 0.;
    close(b.frame(0.)[RECYCLE].efficiency, 151.);
    b.assign(RECYCLE, Kind::Recycle, Product::None, &[]);
    close(b.frame(0.)[RECYCLE].efficiency, 120.);
}

#[test]
fn observation_uses_filler_projection_and_carries_unfinished_progress() {
    let mut b = Base::new();
    b.assign(CONTACT, Kind::Contact, Product::None, &["絮雨"]);
    b.assign(MEETING, Kind::Meeting, Product::None, &["伊内丝"]);
    b.assign(
        DORM,
        Kind::Dormitory,
        Product::None,
        &["闪灵", "红豆", "Free"],
    );
    let vigna = b.id("红豆");
    b.mood[vigna] = 3.;
    let mut obs = Observations::new(9.);
    b.observe(&mut obs, 0., 8.);
    b.observe(&mut obs, 8., 10.);
    let real = b.rates();
    close(real.recovery[vigna], 3.75);
    close(real.recovery[b.game.filler(slot(DORM, 2))], 0.);
    let measured = obs.result(1., false);
    close(measured["recruitmentCount"].as_f64().unwrap(), 24.);
    close(measured["dormRecovery"]["total"].as_f64().unwrap(), 3.75);
    let expected = obs.result(1., true);
    close(expected["recruitmentCount"].as_f64().unwrap(), 2.5);
    let mut one = Observations::new(9.);
    b.observe(&mut one, 0., 10.);
    close(
        expected["clueCount"].as_f64().unwrap(),
        one.result(1., true)["clueCount"].as_f64().unwrap(),
    );
    b.mood[vigna] = 0.;
    b.observe(&mut obs, 10., 11.);
    close(
        obs.result(2., true)["dormRecovery"]["total"]
            .as_f64()
            .unwrap(),
        6.75,
    );
}
