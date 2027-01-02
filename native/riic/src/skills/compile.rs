//! Resolve tooltip membership and numeric literals once per selected inventory.
use super::*;
pub(super) mod production;
mod trading;
use crate::catalog::Operator;
use std::sync::OnceLock;
pub(super) use trading::Rule as TradeRule;

// The calculation engine pins its tooltip lists separately from operator levels.
fn evidence() -> &'static Value {
    static TERMS: OnceLock<Value> = OnceLock::new();
    TERMS.get_or_init(|| {
        serde_json::from_str(include_str!(
            "../../../../ui/src/riic/vendor/data/riic-term-evidence.json"
        ))
        .expect("bundled RIIC term evidence")
    })
}

#[derive(Copy, Clone)]
pub(super) enum Tag {
    Abyssal,
    Rhine,
    Blacksteel,
    Lgd,
    Pinus,
    Glasgow,
    Karlan,
    Sui,
    Elite,
    Kjerag,
    Siracusa,
    Laterano,
    Sargon,
    Student,
    Reserve,
    Rainbow,
    Lee,
    Sami,
    Dungeon,
    Sees,
    MonsterHunter,
    BubbleHunter,
    Knight,
    Platform,
    Durin,
    Exusiai,
    WanderingMedic,
}
pub(super) use Tag::*;

fn tags(op: &Operator) -> u32 {
    let mut mask = 0;
    let mut set = |tag: Tag, yes: bool| {
        if yes {
            mask |= 1 << tag as u32;
        }
    };
    let group = op.group_id.as_deref();
    let team = op.team_id.as_deref();
    let nation = op.nation_id.as_deref();
    for (tag, key, dimension, expected) in [
        (Abyssal, "cc.g.abyssal", group, "abyssal"),
        (Rhine, "cc.g.rh", group, "rhine"),
        (Blacksteel, "cc.g.bs", group, "blacksteel"),
        (Lgd, "cc.g.lgd", group, "lgd"),
        (Pinus, "cc.g.psk", group, "pinus"),
        (Glasgow, "cc.g.glasgow", group, "glasgow"),
        (Karlan, "cc.g.karlan", group, "karlan"),
        (Sui, "cc.g.sui", group, "sui"),
        (Elite, "cc.g.elite", group, "elite"),
        (Kjerag, "cc.g.karlan", nation, "kjerag"),
        (Siracusa, "cc.g.siracusa", nation, "siracusa"),
        (Laterano, "cc.g.laterano", nation, "laterano"),
        (Sargon, "cc.g.sargon", nation, "sargon"),
        (Student, "cc.g.ussg", team, "student"),
        (Reserve, "cc.g.A1", team, "reserve1"),
        (Rainbow, "cc.g.R6", team, "rainbow"),
        (Lee, "cc.g.lda", team, "lee"),
        (Dungeon, "cc.tag.dungeon", None, ""),
    ] {
        let listed = evidence()["terms"][key]["description"]
            .as_str()
            .and_then(|s| s.strip_prefix("包含以下干员\n"));
        set(
            tag,
            listed.map_or(!op.is_alter && dimension == Some(expected), |members| {
                members
                    .split(['、', '\n'])
                    .any(|name| name.trim() == op.name)
            }),
        );
    }
    set(Sami, !op.is_alter && nation == Some("sami"));
    let name = op.name.as_str();
    set(
        Sees,
        matches!(name, "结城理" | "埃癸斯" | "岳羽由加莉" | "虎狼丸"),
    );
    set(
        MonsterHunter,
        matches!(name, "火龙S黑角" | "麒麟R夜刀" | "泰拉大陆调查团"),
    );
    set(
        BubbleHunter,
        matches!(name, "焰狐龙梓兰" | "雷狼龙S空爆" | "罗德岛隐秘队"),
    );
    set(
        Knight,
        matches!(
            name,
            "耀骑士临光"
                | "临光"
                | "瑕光"
                | "鞭刃"
                | "焰尾"
                | "远牙"
                | "灰毫"
                | "野鬃"
                | "正义骑士号"
                | "砾"
                | "薇薇安娜"
        ),
    );
    set(
        Platform,
        matches!(
            op.char_id.as_str(),
            "char_285_medic2"
                | "char_286_cast3"
                | "char_376_therex"
                | "char_4000_jnight"
                | "char_4093_frston"
                | "char_4136_phonor"
                | "char_4188_confes"
                | "char_4227_gallus"
        ),
    );
    set(
        Durin,
        matches!(name, "至简" | "桃金娘" | "褐果" | "杜林" | "特克诺"),
    );
    set(Exusiai, matches!(name, "新约能天使" | "能天使"));
    set(
        WanderingMedic,
        matches!(
            op.char_id.as_str(),
            "char_4041_chnut"
                | "char_473_mberry"
                | "char_449_glider"
                | "char_4114_harold"
                | "char_1016_agoat2"
        ),
    );
    mask
}

#[derive(Copy, Clone, Debug, PartialEq, Eq, Default)]
pub(super) enum Scope {
    #[default]
    Personal,
    Others,
    Room,
}

/// Whole-hour production and clue bonuses. Scheduling and evaluation
/// use the same compiled curve including the sparse twelve-hour boundary.
#[derive(Clone, Copy, Default, Debug)]
pub(super) enum Curve {
    #[default]
    None,
    Ramp {
        base: u8,
        slope: u8,
        cap: u8,
    },
    TwelveHours,
}
impl Curve {
    fn compile(id: &str) -> Self {
        let (base, slope, cap) = match id {
            "manu_prod_spd_addition[100]" => (0, 2, 20),
            "manu_prod_spd_addition[030]" | "manu_prod_spd_addition[031]" => (20, 1, 25),
            "manu_prod_spd_addition[040]" | "manu_prod_spd_addition[041]" => (15, 2, 25),
            "power_rec_spd&addition[000]" => (10, 1, 15),
            "power_rec_spd&addition[001]" => (15, 1, 20),
            "meet_spd_hast[000]" => (20, 2, 30),
            "manu_prod_cost_min[001]" => return Self::TwelveHours,
            _ => return Self::None,
        };
        Self::Ramp { base, slope, cap }
    }
    pub fn value(self, elapsed: f64) -> Option<f64> {
        if !elapsed.is_finite() || elapsed < 0. {
            return None;
        }
        match self {
            Self::None => None,
            Self::TwelveHours => Some(if elapsed >= 12. { 10. } else { 0. }),
            Self::Ramp { base, slope, cap } => {
                Some((f64::from(base) + f64::from(slope) * elapsed.floor()).min(f64::from(cap)))
            }
        }
    }
}

#[derive(Clone, Debug, Default)]
pub(super) struct Buff {
    pub curve: Curve,
    pub kind: Kind,
    pub mood: f64,
    pub scope: Scope,
    pub exp_only: bool,
    pub requires_peer: bool,
    pub companion: Option<Op>,
    pub peer_speed: Option<f64>,
    pub recovery_self: f64,
    pub recovery_room: f64,
    pub recovery_others: bool,
    pub recovery_single: f64,
    pub dorm_effect: recovery::DormEffect,
    pub product: Product,
    pub direct: Option<f64>,
    pub capacity: f64,
    pub per_power: Option<f64>,
    pub per_trade: Option<f64>,
    pub peak: Option<f64>,
    pub formula: production::Formula,
    pub storage: production::Capacity,
    pub power: production::Power,
    pub storage_description: bool,
    pub totter_loss: bool,
    pub totter_snow: bool,
    pub trade: TradeRule,
    pub class: Option<usize>,
    pub class_link: Option<(usize, f64)>,
    pub standardize: bool,
    pub mlynar: bool,
}

fn number(text: &str) -> Option<f64> {
    let len = text
        .as_bytes()
        .iter()
        .take_while(|&&b| b.is_ascii_digit() || matches!(b, b'.' | b'+' | b'-'))
        .count();
    text[..len].parse().ok()
}

pub(super) fn after(text: &str, pattern: &str) -> Option<f64> {
    text.match_indices(pattern)
        .find_map(|(i, _)| number(&text[i + pattern.len()..]))
}

fn prefix(text: &str, pattern: &str) -> Option<f64> {
    text.strip_prefix(pattern).and_then(number)
}

fn class_id(s: &str) -> Option<usize> {
    Some(match s {
        "标准化" => 0,
        "莱茵科技" => 1,
        "红松骑士团" => 2,
        "金属工艺" => 3,
        _ => return None,
    })
}

fn custom_mood(skill: &Skill) -> bool {
    matches!(
        skill.name.as_str(),
        "德才兼备"
            | "异格者"
            | "彩虹小队"
            | "幕后指挥"
            | "学生会会长"
            | "坚毅随和"
            | "潮汐守望"
            | "公事公办"
            | "巴别塔之帜"
            | "孤光共照"
            | "知我为我"
            | "演技的怪物"
            | "互为半身"
            | "生活的重压"
            | "万里传书"
            | "跋山涉水"
            | "春雷响，万物长"
            | "团队精神"
            | "杯莫停"
            | "“未完的故事”"
            | "羁绊相生"
            | "成效优先"
            | "英雄的骄傲·β"
    )
}

impl Buff {
    fn compile(game: &GameData, skill: &Skill) -> Self {
        let d = &skill.description;
        let kind = match skill.room_type.as_str() {
            "CONTROL" => Kind::Central,
            "MEETING" => Kind::Meeting,
            "HIRE" => Kind::Contact,
            "MANUFACTURE" => Kind::Manufacture,
            "TRADING" => Kind::Trading,
            "POWER" => Kind::Power,
            "RECYCLE" => Kind::Recycle,
            "DORMITORY" => Kind::Dormitory,
            "TRAINING" => Kind::Train,
            "WORKSHOP" => Kind::Factory,
            _ => Kind::Empty,
        };
        let mut out = Self {
            curve: Curve::compile(&skill.buff_id),
            kind,
            ..Default::default()
        };
        if kind == Kind::Dormitory {
            out.dorm_effect = recovery::DormEffect::compile(&skill.buff_id);
            out.recovery_self = after(d, "自身心情每小时恢复").unwrap_or(0.);
            out.recovery_others = d.contains("除自身以外所有");
            out.recovery_room = after(d, "宿舍内所有干员的心情每小时恢复+")
                .or_else(|| after(d, "宿舍内除自身以外所有干员的心情每小时恢复+"))
                .unwrap_or(0.);
            out.recovery_single = after(d, "某个干员每小时恢复+")
                .or_else(|| after(d, "某个干员的心情每小时恢复+"))
                .unwrap_or(0.);
            return out;
        }
        if !custom_mood(skill) && !d.contains("宿舍") {
            out.mood = after(d, "心情每小时消耗")
                .or_else(|| after(d, "心情每小时恢复+").map(|v| -v))
                .unwrap_or(0.);
            out.scope = if d.contains("除自身以外") || d.contains("其余干员") {
                Scope::Others
            } else if [
                "当前制造站内所有干员",
                "贸易站内全体干员",
                "贸易站内干员",
                "全体心情",
                "控制中枢内所有干员",
            ]
            .iter()
            .any(|s| d.contains(s))
            {
                Scope::Room
            } else {
                Scope::Personal
            };
            out.exp_only = d.contains("生产作战记录类配方时");
            out.requires_peer = skill.buff_id == "meet_spd&cost_char[000]";
        }
        if let Some((_, tail)) = d.split_once("当与") {
            for marker in [
                "在同一个制造站时",
                "在同一个贸易站时",
                "进驻控制中枢一起工作时",
            ] {
                if let Some((name, text)) = tail.split_once(marker) {
                    out.companion = Some(game.resolve(name).unwrap_or(NONE));
                    out.peer_speed = [
                        "生产力+",
                        "生产力额外+",
                        "订单获取效率+",
                        "订单获取效率额外+",
                    ]
                    .into_iter()
                    .find_map(|token| after(text, token));
                    break;
                }
            }
        }
        out.peak = after(d, "最终达到+");
        match kind {
            Kind::Manufacture => {
                out.formula = production::Formula::compile(&skill.buff_id);
                out.storage = production::Capacity::compile(&skill.buff_id);
                out.storage_description = matches!(out.storage, production::Capacity::RhineClasses)
                    || d.contains("仓库容量上限")
                    || d.contains("仓库上限");
                out.totter_loss = skill.name == "模糊视线";
                out.totter_snow = skill.name == "窗外雪啸";
                for (label, product) in [
                    ("贵金属", Product::Gold),
                    ("作战记录", Product::Exp),
                    ("源石", Product::Fragment),
                ] {
                    if d.contains(&format!("{label}类配方")) {
                        out.product = product;
                        out.direct = d.strip_prefix("进驻制造站时，").and_then(|s| {
                            prefix(
                                s.strip_prefix("当前制造站").unwrap_or(s),
                                &format!("{label}类配方的生产力"),
                            )
                        });
                        break;
                    }
                }
                if out.direct.is_none() {
                    out.direct = d
                        .split('，')
                        .find_map(|s| prefix(s.strip_prefix("当前制造站").unwrap_or(s), "生产力"));
                }
                out.capacity = after(d, "仓库容量上限").unwrap_or(0.);
                out.per_power = after(d, "每个发电站为当前制造站+");
                out.per_trade = after(d, "每个贸易站为当前制造站贵金属类配方的生产力+")
                    .or_else(|| after(d, "每个贸易站为当前制造站+"));
                out.class = skill
                    .name
                    .rsplit_once('·')
                    .and_then(|(name, phase)| match phase {
                        "α" | "β" | "γ" => class_id(name),
                        _ => None,
                    });
                out.class_link = d
                    .split_once("每个")
                    .and_then(|(_, s)| s.split_once("类技能为自身+"))
                    .and_then(|(class, value)| {
                        Some((class_id(class)?, number(value.strip_suffix("%的生产力")?)?))
                    });
                out.standardize = d.contains("莱茵科技类")
                    && d.contains("红松骑士团类")
                    && d.contains("视作标准化类");
                if matches!(out.curve, Curve::TwelveHours) {
                    out.peak = Some(10.);
                }
            }
            Kind::Trading => {
                out.trade = TradeRule::compile(skill, out.peer_speed.is_some());
                out.direct = prefix(d, "进驻贸易站时，订单获取效率+");
                out.capacity = after(d, "订单上限").unwrap_or(0.);
            }
            Kind::Power => {
                out.power = production::Power::compile(&skill.buff_id);
                out.direct = prefix(d, "进驻发电站时，无人机充能速度+");
            }
            Kind::Meeting => out.direct = prefix(d, "进驻会客室时，线索搜集速度提升"),
            Kind::Contact => out.direct = prefix(d, "进驻人力办公室时，人脉资源的联络速度+"),
            Kind::Central => {
                out.direct = prefix(d, "进驻控制中枢时，所有制造站生产力+");
                out.per_trade = after(d, "所有贸易站订单效率+");
                out.mlynar = matches!(
                    skill.name.as_str(),
                    "左膀右臂"
                        | "S.W.E.E.P."
                        | "零食网络"
                        | "清理协议"
                        | "替身"
                        | "必要责任"
                        | "护卫"
                        | "小小的领袖"
                        | "独善其身"
                        | "笑靥如春"
                        | "金盏花诗会"
                        | "捍卫之道"
                        | "博识生手"
                        | "点滴关照"
                        | "总工程师"
                );
            }
            _ => {}
        }
        out
    }
}

/// Conditions attached to a particular character are resolved once per inventory.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Provider {
    Other,
    Ling,
    Dusk,
    Totter,
    Rosmontis,
    Ebenholz,
    Pozemka,
    Kirara,
    Greyy,
    Lancet,
    Justice,
    Whisperain,
    Bassline,
    Iris,
    Czerny,
    Virtuosa,
    Senshi,
    Ulpianus,
    Vigil,
    Ines,
    W,
    Makoto,
    Gummy,
    Yato,
    Noir,
    Tachanka,
    Chimes,
    Shu,
    WaaiFu,
    Chongyue,
    Mulberry,
    MrNothing,
}
impl Provider {
    fn compile(op: &Operator) -> Self {
        use Provider::*;
        let has = |buff: &str| op.skills.iter().any(|s| s.buff_id == buff);
        match op.char_id.as_str() {
            "char_2023_ling" if has("control_costToBD[000]") => Ling,
            "char_2015_dusk" => Dusk,
            "char_4062_totter" => Totter,
            "char_391_rosmon" => Rosmontis,
            "char_4046_ebnhlz" => Ebenholz,
            "char_4055_bgsnow" if has("trade_ord_line_durin[010]") => Pozemka,
            "char_478_kirara" => Kirara,
            "char_1027_greyy2" if has("power_count[000]") => Greyy,
            "char_285_medic2" => Lancet,
            "char_4000_jnight" => Justice,
            "char_436_whispr" if has("hire_spd_bd_n1[000]") => Whisperain,
            "char_4109_baslin" if has("hire_spd_bd_n1_n1[300]") => Bassline,
            "char_338_iris" if has("dorm_rec_bd_n1[000]") => Iris,
            "char_4047_pianst" if has("dorm_rec_bd_n1[100]") => Czerny,
            "char_245_cello" => Virtuosa,
            "char_4143_sensi" => Senshi,
            "char_4145_ulpia" => Ulpianus,
            "char_427_vigil" => Vigil,
            "char_4087_ines" => Ines,
            "char_113_cqbw" => W,
            "char_4217_makoto" => Makoto,
            "char_196_sunbr" => Gummy,
            "char_1029_yato2" => Yato,
            "char_1030_noirc2" => Noir,
            "char_459_tachak" if has("control_mp_bd[010]") => Tachanka,
            "char_4083_chimes" => Chimes,
            "char_2025_shu" => Shu,
            "char_243_waaifu" => WaaiFu,
            "char_2024_chyue" => Chongyue,
            "char_473_mberry" if has("hire_spd_bd_n1_n1[200]") => Mulberry,
            "char_455_nothin" if has("trade_ord_spd_bd_n2[000]") => MrNothing,
            _ => Other,
        }
    }
}

/// Each source is applied separately in the fixed order of the morale rules.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum TeamRecovery {
    Lgd,
    Alter,
    Rainbow,
    Karlan,
    Student,
    Lee,
}

#[derive(Clone, Debug)]
pub(super) struct Profile {
    pub tags: u32,
    pub buffs: Vec<Buff>,
    pub automation: bool,
    pub bubble: bool,
    pub shamare: bool,
    pub jaye: bool,
    pub reduces_limit: bool,
    pub provider: Provider,
    pub team_recovery: Option<TeamRecovery>,
    pub control: morale::Control,
    pub effects: ControlEffects,
    pub mood_kinds: u16,
    pub has_dorm_skill: bool,
    pub fixed_recovery: bool,
    pub personal_penalty: f64,
    pub dream: bool,
}
impl Profile {
    pub fn new(game: &GameData, op: &Operator) -> Self {
        let has = |buff: &str| op.skills.iter().any(|s| s.buff_id == buff);
        let team_recovery = match op.char_id.as_str() {
            "char_010_chen" => Some(TeamRecovery::Lgd),
            "char_1021_kroos2" | "char_1011_lava2" | "char_1024_hbisc2" => {
                Some(TeamRecovery::Alter)
            }
            "char_456_ash" | "char_457_blitz" | "char_458_rfrost" | "char_459_tachak" => {
                Some(TeamRecovery::Rainbow)
            }
            "char_206_gnosis" => Some(TeamRecovery::Karlan),
            "char_197_poca" => Some(TeamRecovery::Student),
            "char_226_hmau" if has("control_mp_cost&faction2[000]") => Some(TeamRecovery::Lee),
            _ => None,
        };
        let buffs: Vec<_> = op.skills.iter().map(|s| Buff::compile(game, s)).collect();
        Self {
            tags: tags(op),
            provider: Provider::compile(op),
            team_recovery,
            control: morale::Control::compile(&op.char_id, has),
            effects: ControlEffects::compile(op, has),
            mood_kinds: buffs
                .iter()
                .filter(|b| b.mood != 0.)
                .fold(0, |mask, b| mask | 1 << b.kind as u8),
            has_dorm_skill: buffs.iter().any(|b| b.kind == Kind::Dormitory),
            fixed_recovery: has("dorm_recExcludeOther[000]"),
            personal_penalty: buffs.iter().map(|b| b.recovery_self.min(0.)).sum(),
            dream: has("dorm_rec_bd_n1_n2[000]"),
            buffs,
            bubble: has("manu_prod_spd_variable3[000]"),
            shamare: has("trade_ord_vodfox[000]"),
            jaye: has("trade_ord_limit_diff[000]"),
            reduces_limit: has("trade_ord_limit_count[000]"),
            automation: op.skills.iter().any(|s| {
                s.room_type == "MANUFACTURE"
                    && s.description.contains("其他干员提供的生产力全部归零")
            }),
        }
    }
}
