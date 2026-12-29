//! Compile the trade post rule once per unlocked stage. A rule can influence
//! both the capacity pass and the later efficiency pass.

use super::Skill;

#[derive(Clone, Copy, Debug, Default)]
pub(in crate::skills) enum Rule {
    #[default]
    Direct,
    OrderEffect,
    Exusiai(bool),
    Wares,
    Glasgow,
    Siege,
    EliteFacilities,
    Catnip,
    Dream,
    Toledo(u8, u8),
    DormLevels(u8),
    Meeting(u8),
    InesAndW,
    Ulpianus(u8, u8),
    SteppedLimit,
    ByLimit,
    Laterano,
    BubbleHunters,
    SuiFacilities,
    Colleagues(u8),
    Cuisine,
    Fireworks,
    Copy(u8),
    Jaye,
    ReduceLimit,
    NoSpeed,
    Resonance(u8),
    GoldLines,
    FixedFive,
    GoldSteps(u8),
    Vigil,
    Texas,
    TexasActive,
    RoomLevel,
    CapacityOnly,
    NeedsPeer,
}

impl Rule {
    pub(super) fn compile(skill: &Skill, peer: bool) -> Self {
        use Rule::*;
        match skill.buff_id.as_str() {
            "trade_ord_spd&formula[000]" => Wares,
            "trade_ord_spd&par[001]" => Glasgow,
            "trade_ord_spd_par[000]" => Siege,
            "trade_ord_spd&tag[010]" => EliteFacilities,
            "trade_ord_spd&limit&bd[000]" => Catnip,
            "trade_ord_spd&limit&bd[002]" => Dream,
            "trade_ord_spd_ext[020]" => Toledo(25, 30),
            "trade_ord_spd_ext[021]" => Toledo(30, 40),
            "trade_ord_spd&dorm&lv[010]" => DormLevels(2),
            "trade_ord_spd&dorm&lv[000]" => DormLevels(1),
            "trade_ord_spd&meet[010]" => Meeting(15),
            "trade_ord_spd&meet[000]" => Meeting(25),
            "trade_ord_par&per[001]" => InesAndW,
            "trade_ord_spd_ext[001]" => Ulpianus(30, 40),
            "trade_ord_spd_ext[000]" => Ulpianus(25, 30),
            "trade_ord_spd_variable3[000]" => SteppedLimit,
            "trade_ord_spd_variable[000]" => ByLimit,
            "trade_ord_spd_par[001]" => Laterano,
            "trade_ord_spd&limit_tag[000]" => BubbleHunters,
            "trade_ord_spd&tag[020]" => SuiFacilities,
            "trade_ord_spd&share[000]" | "trade_ord_spd&share[100]" => Colleagues(15),
            "trade_ord_spd&share[001]" => Colleagues(10),
            "trade_ord_spd&share[002]" | "trade_ord_spd&share[110]" => Colleagues(20),
            "trade_ord_spd_bd[100]" => Cuisine,
            "trade_ord_spd_bd_n2[000]" => Fireworks,
            "trade_ord_vodfox[000]" => Colleagues(45),
            "trade_ord_spd_variable2[001]" => Copy(35),
            "trade_ord_spd_variable2[000]" => Copy(25),
            "trade_ord_limit_diff[000]" => Jaye,
            "trade_ord_limit_count[000]" => ReduceLimit,
            "trade_ord_spd_bd_n1[000]" | "trade_ord_line_durin[010]" => NoSpeed,
            "trade_ord_spd_bd[010]" => Resonance(2),
            "trade_ord_spd_bd[000]" => Resonance(4),
            "trade_ord_spd&gold[100]" => GoldLines,
            "trade_ord_line_gold[010]" => FixedFive,
            "trade_ord_spd&gold[010]" => GoldSteps(2),
            "trade_ord_spd&gold[000]" => GoldSteps(4),
            "trade_ord_limit&cost_P[020]" => Vigil,
            "trade_ord_limit&cost_P[001]" => Texas,
            "trade_ord_limit&cost_P[000]" => TexasActive,
            "trade_ord_limit&trade&lv[000]" | "trade_ord_limit&trade&lv[001]" => RoomLevel,
            "trade_ord_limit&cost_P[010]" | "trade_ord_limit&cost[000]" | "trade_cost[000]" => {
                CapacityOnly
            }
            "trade_cost&bd2[000]" | "trade_cost&bd2[001]" => NeedsPeer,
            id => {
                let quantified = peer
                    || ["高品质", "特别订单", "独占订单", "违约订单", "赤金交付数"]
                        .iter()
                        .any(|term| skill.description.contains(term));
                if id == "trade_ord_spd&multiPar[100]" {
                    Exusiai(quantified)
                } else if quantified {
                    OrderEffect
                } else {
                    Direct
                }
            }
        }
    }
}
