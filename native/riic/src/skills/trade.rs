//! Resolve named partners, copy effects and order capacity in that order.
use super::compile::TradeRule as Rule;
use super::*;

#[derive(Default, Copy, Clone)]
struct Contribution {
    active_limit: f64,
    live_limit: f64,
    speed: f64,
    from_limit: f64,
    copy_cap: f64,
}

fn limits(v: View, g: &Global, r: Room, op: Op) -> Contribution {
    let game = v.game;
    let mut c = Contribution::default();
    for (_, buff) in v.skills(op, r) {
        let partner = |name: &str, value| {
            let mut active = 0.;
            let mut present = 0.;
            for p in v.present(r) {
                if game.name(p) == name {
                    present = value;
                    if v.mood[p] > 0. {
                        active = value;
                    }
                }
            }
            (active, present)
        };
        let level = v.layout.levels[r] as f64;
        let (a, l) = match buff.trade {
            Rule::RoomLevel => (level, level),
            Rule::Vigil => partner("伺夜", 2.),
            Rule::Texas => partner("德克萨斯", 4.),
            Rule::TexasActive => (partner("德克萨斯", 2.).0, buff.capacity),
            Rule::Copy(cap) => {
                c.copy_cap = cap as f64;
                (0., 0.)
            }
            _ => (buff.capacity, buff.capacity),
        };
        c.active_limit += a;
        c.live_limit += l;
    }
    if v.tag(op, Kjerag) && g.control.has(Support::Gnosis) {
        c.active_limit += 6.;
        if g.control.has(Support::GnosisTrade) {
            c.live_limit += 6.;
            c.speed -= 15.;
        }
    }
    if game.name(op) == "赫德雷" && g.control.has(Support::Wisadel) {
        c.active_limit += 2.;
        c.live_limit += 2.;
    }
    if g.control.has(Support::Umiri) && v.tag(op, Siracusa) {
        c.speed += 5.;
    }
    if v.tag(op, Glasgow) && g.control.has(Support::Delphine) {
        c.speed += 10.;
    }
    c
}

fn speed(v: View, g: &Global, workers: &[Op], buff: &Buff, increase: f64) -> Option<f64> {
    let count = |tag| workers.iter().filter(|&&p| v.tag(p, tag)).count() as f64;
    let others = workers.len().saturating_sub(1) as f64;
    let mut applied = match buff.trade {
        Rule::Wares => 30. + g.wares as f64 * 2.,
        Rule::Glasgow => {
            if count(Glasgow) > 0. {
                40.
            } else {
                30.
            }
        }
        Rule::Siege => {
            return Some(
                count(Glasgow) * 20.
                    + if workers.iter().any(|&p| v.game.name(p) == "推进之王") {
                        35.
                    } else {
                        0.
                    },
            );
        }
        Rule::EliteFacilities => 25. + g.elite_facilities.min(10) as f64 * 2.,
        Rule::Catnip => 5. + g.catnip * 3.,
        Rule::Dream => 25. + g.dream_level * 3.,
        Rule::Toledo(low, high) => f64::from(if g.toledo { high } else { low }),
        Rule::DormLevels(scale) => v.dorm_levels() * f64::from(scale),
        Rule::Meeting(base) => f64::from(base) + v.layout.levels[MEETING].min(3) as f64 * 5.,
        Rule::InesAndW => 30. + f64::from(g.ines) * 5. + f64::from(g.w) * 5.,
        Rule::Ulpianus(low, high) => f64::from(if g.ulpianus { high } else { low }),
        Rule::SteppedLimit => ((increase / 5.).floor() * 25.).min(100.),
        Rule::ByLimit => increase * 4.,
        Rule::Laterano => count(Laterano) * 15.,
        Rule::BubbleHunters => g.bubble_traders * 20.,
        Rule::SuiFacilities => g.sui_facilities.min(5) as f64 * 4.,
        Rule::Colleagues(scale) => others * f64::from(scale),
        Rule::Cuisine => g.cuisine,
        Rule::Fireworks => g.fireworks,
        Rule::Copy(_) | Rule::Jaye | Rule::ReduceLimit | Rule::NoSpeed => 0.,
        Rule::Resonance(scale) => (g.resonance / f64::from(scale)).floor(),
        Rule::GoldLines => g.lines * 5.,
        Rule::FixedFive => 5.,
        Rule::GoldSteps(scale) => 5. + (g.lines / f64::from(scale)).floor() * 15.,
        Rule::Vigil | Rule::Texas | Rule::TexasActive | Rule::RoomLevel | Rule::CapacityOnly => {
            return Some(0.);
        }
        Rule::NeedsPeer => return (others > 0.).then_some(0.),
        Rule::OrderEffect | Rule::Exusiai(true) => buff.direct.unwrap_or_default(),
        Rule::Direct | Rule::Exusiai(false) => buff.direct?,
    };
    if matches!(buff.trade, Rule::Exusiai(_)) {
        if count(Exusiai) > 0. {
            applied += 25.;
        }
    } else if buff.companion.is_some_and(|p| workers.contains(&p)) {
        applied += buff.peer_speed.unwrap_or(0.);
    }
    Some(applied)
}

pub(super) fn trade(
    v: View,
    g: &Global,
    r: Room,
    entered: &[f64],
    time: f64,
    elite0: bool,
    diag: &mut Diagnostics,
) -> RoomEval {
    let ids: recovery::Residents = v.awake(r).collect();
    let game = v.game;
    let shamare = ids.iter().any(|&op| v.book.profiles[op].shamare);
    let jaye = ids.iter().position(|&op| v.book.profiles[op].jaye);
    let mut contributions = [Contribution::default(); WIDTH];
    let mut increase = 0.;
    let mut global = g.trade_bonus;
    if g.control.has(Support::SilverAshTrade)
        && ids.iter().filter(|&&op| v.tag(op, Kjerag)).count() >= 3
    {
        global += 10.;
    }
    for (i, &op) in ids.iter().enumerate() {
        let c = limits(v, g, r, op);
        increase += c.active_limit.max(0.);
        global += c.speed;
        contributions[i] = c;
    }
    let level = v.layout.levels[r];
    let mut total = 0.;
    let mut best = -1.;
    let mut quality = 0;
    let mut quality_warmup = 1.;
    for (i, &op) in ids.iter().enumerate() {
        let c = &mut contributions[i];
        for (skill, buff) in v.skills(op, r) {
            if let Some(value) = speed(v, g, &ids, buff, increase) {
                if shamare && game.id(op) != "char_254_vodfox" {
                    continue;
                }
                total += value;
                c.speed += value;
                if matches!(buff.trade, Rule::ByLimit | Rule::SteppedLimit) {
                    c.from_limit += value;
                }
            } else {
                unquantified(v, r, op, skill, diag);
            }
        }
        let hours = game.ops[op].quality_hours;
        if hours != 0 {
            let progress = ((time - entered[op]).max(0.).floor() / hours as f64).min(1.);
            let strength = ((if hours == 5 { 0.85 } else { 0.55 })
                - if level == 3 { 0.2 } else { 0. })
                * progress;
            if strength > best {
                quality = if hours == 5 { 2 } else { 1 };
                quality_warmup = progress;
                best = strength;
            }
        }
    }
    let base = 4. + level as f64 * 2.;
    let mut limit =
        Some((base + contributions.iter().map(|c| c.live_limit).sum::<f64>()).max(1.) as usize);
    let copy = |supplied: f64, cap: f64| ((supplied / 5.).floor() * 5.).clamp(0., cap);
    if let Some(i) = jaye {
        if !shamare {
            let mut other = 0.;
            let mut cap = 0.;
            let mut active = base;
            let mut live = base;
            for (j, c) in contributions.iter().enumerate() {
                if j == i {
                    continue;
                }
                if c.copy_cap > 0. {
                    cap = c.copy_cap;
                    continue;
                }
                other += (c.speed - c.from_limit).max(0.);
                active += c.active_limit;
                live += c.live_limit;
            }
            let copied = copy(other, cap);
            let reduction = if elite0 || !v.book.profiles[ids[i]].reduces_limit {
                0.
            } else {
                ((other + copied) / 10.).floor()
            };
            limit = Some((live - reduction).max(1.) as usize);
            total += (active - reduction).max(1.) * 4.;
            total += copied;
        }
        // The reference checks Shamare's presence for live capacity at every
        // phase. Only her unlocked trade skill clears colleagues' efficiency.
        if ids.iter().any(|&op| game.name(op) == "巫恋") {
            limit = None;
        }
    } else if !shamare {
        let supplied = contributions
            .iter()
            .filter(|c| c.copy_cap == 0.)
            .map(|c| c.speed)
            .sum();
        for c in contributions.iter().filter(|c| c.copy_cap > 0.) {
            total += copy(supplied, c.copy_cap);
        }
    }
    total += global;
    RoomEval {
        efficiency: 100. + ids.len() as f64 + total,
        trade_limit: limit,
        quality,
        quality_warmup,
        ..Default::default()
    }
}
