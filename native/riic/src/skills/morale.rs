//! Hourly work consumption. Assignment order is stable to preserve summation order.
use super::*;

/// Some control center rules check presence even before the second skill unlocks.
#[derive(Clone, Copy, Debug)]
pub(super) enum Control {
    Reset,
    Varkis,
    Cetsyr,
    Chongyue,
    Sakiko,
    Mutsumi,
    Dolris,
    Amoris,
    Gladiia,
    Mlynar,
    Wisadel,
    Other,
}

impl Control {
    pub fn compile(id: &str, has: impl Fn(&str) -> bool) -> Self {
        match id {
            "char_2023_ling" if has("control_facCostReset[000]") => Self::Reset,
            "char_4166_varkis" => Self::Varkis,
            "char_4134_cetsyr" => Self::Cetsyr,
            "char_2024_chyue" => Self::Chongyue,
            "char_4182_oblvns" => Self::Sakiko,
            "char_4183_mortis" => Self::Mutsumi,
            "char_4184_dolris" if has("control_dorm_rec2[000]") => Self::Dolris,
            "char_4185_amoris" if has("control_mp&meet_spd[000]") => Self::Amoris,
            "char_474_glady" => Self::Gladiia,
            "char_4064_mlynar" if has("control_mp_lonely[000]") => Self::Mlynar,
            "char_1035_wisdel" if has("control_mp_expand_double[000]") => Self::Wisadel,
            _ => Self::Other,
        }
    }
}

fn work_rooms() -> impl Iterator<Item = Room> {
    std::iter::once(CENTRAL)
        .chain(OUTPUT..ROOMS)
        .chain([CONTACT, MEETING, RECYCLE])
}

pub(super) fn compute(v: View, rates: &mut [f64], forecast: bool) {
    rates.fill(if forecast { f64::NAN } else { 0. });
    let game = v.game;
    let central = v.awake(CENTRAL);
    let mut controls = [None; Control::Other as usize + 1];
    let mut active = 0;
    for op in central.clone().rev() {
        active += 1;
        controls[v.book.profiles[op].control as usize] = Some(op);
    }
    let get = |role: Control| controls[role as usize];
    let base = 1. - active as f64 * 0.05;
    let reset = get(Control::Reset).is_some();
    let mut mood_rooms = [false; ROOMS];
    let mut providers = [0u8; TeamRecovery::Lee as usize + 1];
    let mut chimes = None;
    let mut shu = None;
    let mut waai_fu = None;
    let protected = |r: Room, op: Op| reset && r == CENTRAL && v.tag(op, Sui);
    for r in work_rooms() {
        let correction = if matches!(v.layout.kinds[r], Kind::Manufacture | Kind::Trading) {
            v.board.occupants(r).count().saturating_sub(1).min(2) as f64 * 0.05
        } else {
            0.
        };
        for op in v.present(r) {
            rates[op] = if v.mood[op] > 0. {
                let profile = &v.book.profiles[op];
                mood_rooms[r] |= profile.mood_kinds & (1 << v.layout.kinds[r] as u8) != 0;
                if let Some(rule) = profile.team_recovery {
                    providers[rule as usize] += 1;
                }
                match profile.provider {
                    Provider::Chimes if v.layout.kinds[r] == Kind::Trading => {
                        chimes = Some((r, op))
                    }
                    Provider::Shu if v.layout.kinds[r] == Kind::Manufacture => shu = Some(r),
                    Provider::WaaiFu if v.layout.kinds[r] == Kind::Manufacture => waai_fu = Some(r),
                    _ => {}
                }
                base - correction
            } else {
                0.
            };
        }
    }
    for r in [FACTORY, TRAIN] {
        for op in v.present(r) {
            rates[op] = 0.;
        }
    }
    let mut add = |r: Room, op: Op, delta: f64| {
        if !protected(r, op) {
            rates[op] += delta;
        }
    };
    let mut recovery = 0.;
    for r in work_rooms().filter(|&r| mood_rooms[r]) {
        for source in v.awake(r) {
            for buff in &v.book.profiles[source].buffs {
                let delta = buff.mood;
                if delta == 0.
                    || buff.kind != v.layout.kinds[r]
                    || (buff.exp_only && v.product(r) != Product::Exp)
                {
                    continue;
                }
                if let Some(peer) = buff.companion
                    && !v.awake(r).any(|op| op == peer)
                {
                    continue;
                }
                if buff.requires_peer && !v.awake(r).any(|op| op != source) {
                    continue;
                }
                match buff.scope {
                    Scope::Personal => {
                        if !(waai_fu == Some(r) && delta > 0.) {
                            add(r, source, delta);
                        }
                    }
                    Scope::Others | Scope::Room => {
                        for target in v.awake(r) {
                            if buff.scope == Scope::Room || target != source {
                                add(r, target, delta);
                            }
                        }
                    }
                }
            }
        }
    }
    // Count active sources across work rooms, then apply each grant to the
    // control center in source order, preserving floating-point additions.
    for rule in [
        TeamRecovery::Lgd,
        TeamRecovery::Alter,
        TeamRecovery::Rainbow,
        TeamRecovery::Karlan,
        TeamRecovery::Student,
        TeamRecovery::Lee,
    ] {
        let sources = providers[rule as usize];
        if sources == 0 {
            continue;
        }
        let eligible = |op: Op| match rule {
            TeamRecovery::Lgd => v.tag(op, Lgd),
            TeamRecovery::Alter => game.ops[op].is_alter,
            TeamRecovery::Rainbow => v.tag(op, Rainbow),
            TeamRecovery::Karlan => v.tag(op, Kjerag) || v.tag(op, Karlan),
            TeamRecovery::Student => v.tag(op, Student),
            TeamRecovery::Lee => v.tag(op, Lee),
        };
        let count = central.clone().filter(|&op| eligible(op)).count() as f64;
        for _ in 0..sources {
            for op in central.clone() {
                add(CENTRAL, op, -count * 0.05);
                if rule == TeamRecovery::Lee && eligible(op) {
                    add(CENTRAL, op, -count * 0.2);
                }
            }
        }
    }
    if let Some(op) = get(Control::Varkis)
        && central.clone().any(|p| p != op && v.tag(p, Sargon))
    {
        add(CENTRAL, op, 0.02);
    }
    if let Some(op) = get(Control::Cetsyr)
        && game.has(op, "control_mp_cost_double[001]")
        && let Some(amiya) = central.clone().find(|&p| game.name(p) == "阿米娅")
    {
        add(CENTRAL, op, -0.1);
        add(CENTRAL, amiya, -0.1);
    }
    if let Some(op) = get(Control::Chongyue) {
        add(CENTRAL, op, 0.5);
    }
    let sakiko = get(Control::Sakiko);
    let mutsumi = get(Control::Mutsumi);
    let enthusiasm = if sakiko.is_some() || mutsumi.is_some() {
        v.enthusiasm()
    } else {
        0.
    };
    if let Some(op) = sakiko
        && enthusiasm >= 40.
    {
        add(CENTRAL, op, 0.05);
    }
    if let Some(op) = mutsumi
        && !(sakiko.is_some() && game.has(op, "control_mp_cost_reset[000]"))
    {
        add(CENTRAL, op, (enthusiasm / 8.).floor() * 0.01);
    }
    if let Some(op) = sakiko {
        if get(Control::Dolris).is_some() {
            add(CENTRAL, op, -0.1);
        }
        if get(Control::Amoris).is_some() {
            add(CENTRAL, op, 0.05);
        }
    }
    if let Some(op) = get(Control::Gladiia) {
        let mut hunters = 0.;
        for (s, p) in v.board.occupied() {
            if !v.tag(p, Abyssal) {
                continue;
            }
            hunters += if !dorm(room(s)) {
                1.
            } else if v.mood[p] >= 24. - EPS {
                -2.
            } else {
                -1.
            };
        }
        add(CENTRAL, op, 0.5 * hunters);
    }
    let chongyue =
        get(Control::Chongyue).is_some_and(|op| game.has(op, "control_mp_bd_cost_expand[000]"));
    let fireworks = if chimes.is_some() || chongyue {
        v.fireworks()
    } else {
        0.
    };
    if let Some((r, op)) = chimes {
        let k = if game.has(op, "trade_cost&bd2[001]") {
            0.02
        } else {
            0.01
        };
        for p in v.awake(r) {
            add(r, p, -0.1 - (fireworks / 10.).floor() * k);
        }
    }
    if let Some(r) = shu {
        for p in v.awake(r) {
            add(r, p, -0.1);
        }
    }
    let mlynar = get(Control::Mlynar).is_some();
    let expansion = if mlynar {
        central
            .clone()
            .flat_map(|op| v.skills(op, CENTRAL))
            .filter(|(_, b)| b.mlynar)
            .count() as f64
            * 0.05
    } else {
        0.
    };
    if get(Control::Wisadel).is_some() {
        recovery = if get(Control::Cetsyr).is_some() {
            0.2
        } else {
            0.1
        };
    }
    if chongyue {
        recovery = f64::max(recovery, 0.05 + (fireworks / 20.).floor() * 0.05);
    }
    if !mlynar && recovery == 0. {
        return;
    }
    for r in work_rooms().skip(1) {
        let extra = if mlynar
            && matches!(
                v.layout.kinds[r],
                Kind::Power | Kind::Contact | Kind::Meeting
            ) {
            0.1
        } else {
            0.
        };
        let amount = recovery.max(expansion + extra);
        if amount > 0. {
            for p in v.awake(r) {
                add(r, p, -amount);
            }
        }
    }
}

/// Bands::capture already found each threshold occupant on this board.
/// Only those slots need directional adjustment. With an empty mask the
/// original mood column can be read directly.
pub(super) fn physical<'a>(
    v: View<'a>,
    work: &mut [f64],
    adjusted: &'a mut [f64],
    refresh_work: bool,
    mut thresholds: u128,
) -> &'a [f64] {
    if refresh_work {
        compute(v, work, false);
    }
    if thresholds == 0 {
        return v.mood;
    }
    adjusted.copy_from_slice(v.mood);
    let mut changed = false;
    while thresholds != 0 {
        let slot = thresholds.trailing_zeros() as usize;
        thresholds &= thresholds - 1;
        let op = v.board.slots[slot];
        let m = v.mood[op];
        let direction = if dorm(room(slot)) {
            1.
        } else if work[op] == 0. {
            0.
        } else {
            -work[op].signum()
        };
        adjusted[op] = m + direction * EPS * 2.;
        if direction != 0.
            && (m - 12.).abs() < EPS
            && matches!(v.provider(op), Provider::Ling | Provider::Dusk)
        {
            changed = true;
        }
    }
    if refresh_work && changed {
        compute(
            View {
                mood: adjusted,
                ..v
            },
            work,
            false,
        );
    }
    adjusted
}

#[test]
fn control_presence_and_unlocked_grants_are_independent() {
    let game = std::sync::Arc::new(GameData::bundled().unwrap());
    let [wisadel, cetsyr, chongyue, ling, fang] =
        ["维什戴尔", "魔王", "重岳", "令", "芬"].map(|name| game.lookup(name).unwrap());
    let mut layout = Layout::default();
    layout.kinds[CENTRAL] = Kind::Central;
    layout.kinds[OUTPUT] = Kind::Manufacture;
    let mut board = Board::default();
    board.slots[..3].copy_from_slice(&[wisadel, cetsyr, chongyue]);
    board.slots[slot(OUTPUT, 0)] = fang;
    let mut mood = vec![24.; game.len()];
    let selected = |text: &str| {
        game.for_settings(&json!({"operatorMode":"custom","operatorText":text}))
            .unwrap()
    };
    let low = selected("维什戴尔,0,1\n魔王,0,1\n重岳,0,1\n令,0,1");
    let mixed = selected("魔王,0,1\n重岳,0,1");
    let forecast = |data: &GameData, board: &Board, mood: &[f64]| {
        data.book().forecast(data, &layout, board, mood).work
    };
    let base = 1. - 3. * 0.05;
    let rates = forecast(&low, &board, &mood);
    assert_eq!(rates[fang], base);
    assert_eq!(rates[chongyue], base + 0.5);
    assert_eq!(forecast(&mixed, &board, &mood)[fang], base - 0.2);
    mood[cetsyr] = 0.;
    assert_eq!(forecast(&mixed, &board, &mood)[fang], 1. - 2. * 0.05 - 0.1);
    board.slots[0] = ling;
    assert_eq!(forecast(&low, &board, &mood)[chongyue], 1. - 2. * 0.05);
}

#[test]
fn active_room_rules_still_check_the_product_and_awake_peers() {
    let game = GameData::bundled().unwrap();
    let [click, asbestos, waai_fu, clemensa, fang] =
        ["卡达", "石棉", "槐琥", "克莱门莎", "芬"].map(|name| game.lookup(name).unwrap());
    let mut layout = Layout::default();
    layout.kinds[OUTPUT] = Kind::Manufacture;
    layout.kinds[MEETING] = Kind::Meeting;
    let mut board = Board::default();
    board.slots[slot(OUTPUT, 0)..slot(OUTPUT, 3)].copy_from_slice(&[click, asbestos, waai_fu]);
    board.slots[slot(MEETING, 0)..slot(MEETING, 2)].copy_from_slice(&[clemensa, fang]);
    let mut mood = vec![24.; game.len()];
    board.products[OUTPUT] = Product::Exp;
    let work = game.book().forecast(&game, &layout, &board, &mood).work;
    assert_eq!(work[click], 0.9 - 0.25);
    // Waai Fu cancels only the positive cost of Asbestos' two skills.
    assert_eq!(work[asbestos], 0.9 - 0.25);
    assert_eq!(work[clemensa], 1. + 1. + 1.);
    board.products[OUTPUT] = Product::Gold;
    mood[waai_fu] = 0.;
    mood[fang] = 0.;
    let work = game.book().forecast(&game, &layout, &board, &mood).work;
    assert_eq!(work[click], 0.9);
    assert_eq!(work[asbestos], 0.9 + 0.25 - 0.25);
    assert_eq!(work[clemensa], 1. + 1.);
}
