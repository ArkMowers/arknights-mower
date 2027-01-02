//! Manufacture and power room efficiency. Resolve capacity before capacity-dependent skills.
use super::compile::production::{Capacity, Formula, Power};
use super::*;

fn capacity(v: View, g: &Global, r: Room, op: Op, classes: &[f64; 4], buff: &Buff) -> f64 {
    match buff.storage {
        Capacity::Drink => g.drink * 2.,
        Capacity::RhineClasses => classes[1] * 5.,
        Capacity::Occupants => v.board.occupants(r).count() as f64 * 5.,
        Capacity::Experience if v.product(r) != Product::Exp => 0.,
        Capacity::LowMood => {
            if v.mood[op] < 12. {
                6.
            } else {
                0.
            }
        }
        _ => buff.capacity,
    }
}

fn central(v: View, g: &Global, r: Room, automation: bool) -> f64 {
    let mut sum = g.manufacture_bonus;
    let product = v.product(r);
    let count = |tag| v.awake(r).filter(|&p| v.tag(p, tag)).count() as f64;
    if g.control.has(Support::Jessica) {
        sum += count(Blacksteel) * 5.;
    }
    if g.control.has(Support::Sakiko) && product == Product::Gold {
        let rate = if g.control.has(Support::SakikoGold) {
            1.
        } else {
            0.5
        };
        sum += rate * (1. + (v.enthusiasm() / 20.).floor());
    }
    if g.justice && v.awake(r).any(|op| v.game.name(op) == "野鬃") {
        sum += 5.;
    }
    if g.control.has(Support::VivianaKnights) {
        sum += count(Knight) * 7.;
    }
    // Gladiia grants production to physical hunters, even exhausted residents.
    if !automation {
        let scale = if g.control.has(Support::GladiiaElite) {
            10.
        } else if g.control.has(Support::Gladiia) {
            5.
        } else {
            0.
        };
        sum += (g.hunters * v.count(r, Abyssal) as f64).min(9.) * scale;
    }
    if g.control.has(Support::Flametail) {
        sum += count(Pinus)
            * match product {
                Product::Exp => 10.,
                Product::Gold => -10.,
                _ => 0.,
            };
    }
    sum
}

pub(super) fn manufacture(
    v: View,
    g: &Global,
    r: Room,
    entered: &[f64],
    time: f64,
    diag: &mut Diagnostics,
) -> RoomEval {
    let ids: recovery::Residents = v.awake(r).collect();
    let automation = ids.iter().any(|&op| v.book.profiles[op].automation);
    let mut classes = [0.; 4];
    let mut standardize = false;
    for &op in &ids {
        for (_, buff) in v.skills(op, r) {
            if let Some(class) = buff.class {
                classes[class] += 1.;
            }
            standardize |= buff.standardize;
        }
    }
    if standardize {
        classes[0] += classes[1] + classes[2];
    }
    let mut capacity_bonus = 0.;
    let mut bubble_bonus = 0.;
    let mut bubble = false;
    for &op in &ids {
        let amount = v
            .skills(op, r)
            .map(|(_, buff)| capacity(v, g, r, op, &classes, buff))
            .sum::<f64>();
        capacity_bonus += amount;
        bubble_bonus += amount.max(0.) * if amount > 16. { 3. } else { 1. };
        bubble |= v.book.profiles[op].bubble;
    }
    let product = v.product(r);
    let gold = |value| if product == Product::Gold { value } else { 0. };
    let exp = |value| if product == Product::Exp { value } else { 0. };
    let mut total = 0.;
    let mut copyable = 0.;
    let mut copy = NONE;
    for &op in &ids {
        for (skill, buff) in v.skills(op, r) {
            let mut facility = false;
            let fits = buff.product == Product::None || product == buff.product;
            let value =
                match buff.formula {
                    Formula::Sees => 20. + g.count(Sees).min(4) as f64 * 5.,
                    Formula::Occupants => v.board.occupants(r).count() as f64 * 10.,
                    Formula::Catnip => 5. + g.catnip,
                    Formula::Experience => exp(30.),
                    Formula::Students => {
                        exp(if ids.iter().any(|&id| id != op && v.tag(id, Student)) {
                            40.
                        } else {
                            30.
                        })
                    }
                    Formula::Cuisine => g.cuisine,
                    Formula::DormGold => {
                        facility = true;
                        gold(v.dorm_levels())
                    }
                    Formula::RhineGold => gold(g.count(Rhine).min(5) as f64 * 3.),
                    Formula::Fireworks { unit, bonus } => {
                        (g.fireworks / f64::from(unit)).floor() * f64::from(bonus)
                    }
                    Formula::Training => {
                        facility = true;
                        v.layout.levels[TRAIN].min(3) as f64 * 10.
                    }
                    Formula::Platforms(rate) => {
                        facility = true;
                        gold(g.platforms * f64::from(rate))
                    }
                    Formula::ReserveTeam => {
                        ids.iter().filter(|&&id| v.tag(id, Reserve)).count() as f64 * 10.
                    }
                    Formula::Gummy => {
                        if g.gummy {
                            exp(35.)
                        } else {
                            0.
                        }
                    }
                    Formula::BlacksteelGold => gold(g.count(Blacksteel).min(3) as f64 * 2.),
                    Formula::Robots(unit) => (g.robots / f64::from(unit)).floor() * 5.,
                    Formula::Bubble => bubble_bonus,
                    Formula::Thought(unit) => (g.thought / f64::from(unit)).floor(),
                    Formula::Copy => {
                        copy = op;
                        0.
                    }
                    Formula::Support => 0.,
                    Formula::TeamCost if g.fireworks != 0. || ids.len() > 1 => 0.,
                    Formula::Capacity => {
                        if bubble {
                            0.
                        } else {
                            capacity_bonus * 2.
                        }
                    }
                    _ if buff.peak.is_some() => {
                        buff.curve.value(time - entered[op]).or(buff.peak).unwrap()
                    }
                    _ if buff.direct.is_none()
                        && (capacity(v, g, r, op, &classes, buff) != 0.
                            || buff.storage_description) =>
                    {
                        0.
                    }
                    _ if v.provider(op) == Provider::Totter && buff.totter_loss => {
                        30. - ((24. - v.mood[op]).max(0.) / 4.).floor() * 5.
                    }
                    _ if v.provider(op) == Provider::Totter && buff.totter_snow => {
                        if v.mood[op] < 12. { 10. } else { 0. }
                    }
                    _ if buff.per_power.is_some() => {
                        facility = true;
                        buff.per_power.unwrap() * g.effective_power
                    }
                    _ if buff.per_trade.is_some() => {
                        facility = true;
                        if fits {
                            buff.per_trade.unwrap() * g.trading
                        } else {
                            0.
                        }
                    }
                    _ => {
                        if buff.direct.is_none()
                            && buff.class_link.is_none()
                            && buff.peer_speed.is_none()
                            && !buff.standardize
                            && fits
                        {
                            unquantified(v, r, op, skill, diag);
                        }
                        if fits { buff.direct.unwrap_or(0.) } else { 0. }
                    }
                };
            if automation && !v.book.profiles[op].automation && !facility {
                continue;
            }
            let mut applied = value;
            if let Some((class, rate)) = buff.class_link {
                applied += classes[class] * rate;
            }
            if fits && buff.companion.is_some_and(|other| ids.contains(&other)) {
                applied += buff.peer_speed.unwrap_or(0.);
            }
            if !facility && v.provider(op) != Provider::WaaiFu {
                copyable += applied;
            }
            total += applied;
        }
    }
    if copy != NONE && !automation {
        if g.control.has(Support::Viviana) {
            copyable += ids
                .iter()
                .filter(|&&id| id != copy && v.tag(id, Knight))
                .count() as f64
                * 7.;
        }
        total += ((copyable / 5.).floor() * 5.).min(40.);
    }
    total += central(v, g, r, automation);
    RoomEval {
        efficiency: 100. + ids.len() as f64 + total,
        capacity_bonus,
        quality_warmup: 1.,
        ..Default::default()
    }
}

pub(super) fn power(
    v: View,
    g: &Global,
    r: Room,
    entered: &[f64],
    time: f64,
    diag: &mut Diagnostics,
) -> RoomEval {
    let mut total = 0.;
    for op in v.awake(r) {
        let other = |tag| {
            (OUTPUT..ROOMS)
                .filter(|&p| v.layout.kinds[p] == Kind::Power)
                .flat_map(|p| v.awake(p))
                .any(|id| id != op && v.tag(id, tag))
        };
        for (skill, buff) in v.skills(op, r) {
            total += match buff.power {
                Power::Makoto => {
                    if g.makoto {
                        20.
                    } else {
                        15.
                    }
                }
                Power::DormLevels => v.dorm_levels() * 0.5,
                Power::Rhine => {
                    10. + g
                        .count(Rhine)
                        .saturating_sub(v.tag(op, Rhine) as usize)
                        .min(5) as f64
                        * 3.
                }
                _ if buff.peak.is_some() => {
                    buff.curve.value(time - entered[op]).or(buff.peak).unwrap()
                }
                Power::Support => 0.,
                Power::Drones => 25.,
                Power::Laterano => {
                    if other(Laterano) {
                        5.
                    } else {
                        0.
                    }
                }
                Power::Kaltsit => {
                    if v.present(CENTRAL).any(|p| v.game.name(p) == "凯尔希") {
                        5.
                    } else {
                        0.
                    }
                }
                Power::Platform => {
                    if other(Platform) {
                        5.
                    } else {
                        0.
                    }
                }
                Power::Logos => {
                    if v.present(TRAIN).any(|p| v.game.name(p) == "逻各斯") {
                        5.
                    } else {
                        0.
                    }
                }
                _ => buff.direct.unwrap_or_else(|| {
                    unquantified(v, r, op, skill, diag);
                    0.
                }),
            };
        }
    }
    RoomEval {
        efficiency: 100. + v.awake(r).count() as f64 * 5. + total,
        quality_warmup: 1.,
        ..Default::default()
    }
}
