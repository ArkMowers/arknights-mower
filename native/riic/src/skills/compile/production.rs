//! Unlocked stages in production rooms. Resolve capacity independently
//! of efficiency because one skill can contribute to both calculations.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(in crate::skills) enum Capacity {
    #[default]
    General,
    Drink,
    RhineClasses,
    Occupants,
    Experience,
    LowMood,
}
impl Capacity {
    pub(super) fn compile(id: &str) -> Self {
        match id {
            "manu_prod_bd[000]" => Self::Drink,
            "manu_skill_limit[000]" => Self::RhineClasses,
            "manu_prod_spd&manu[000]" | "manu_prod_spd&manu[100]" => Self::Occupants,
            "manu_formula_limit[0000]" | "manu_formula_limit[010]" | "manu_formula_limit[020]" => {
                Self::Experience
            }
            "manu_prod_spd_addition&cost[000]" => Self::LowMood,
            _ => Self::General,
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(in crate::skills) enum Formula {
    #[default]
    General,
    Sees,
    Occupants,
    Catnip,
    Experience,
    Students,
    Cuisine,
    DormGold,
    RhineGold,
    Fireworks {
        unit: u8,
        bonus: u8,
    },
    Training,
    Platforms(u8),
    ReserveTeam,
    Gummy,
    BlacksteelGold,
    Robots(u8),
    Bubble,
    Thought(u8),
    Copy,
    Support,
    TeamCost,
    Capacity,
}
impl Formula {
    pub(super) fn compile(id: &str) -> Self {
        match id {
            "manu_prod_spd&bd[000]" => Self::Sees,
            "manu_prod_spd&manu[100]" => Self::Occupants,
            "manu_prod_spd&limit&bd[000]" => Self::Catnip,
            "manu_formula_spd&bd[000]" => Self::Experience,
            "manu_formula_spd&bd[001]" => Self::Students,
            "manu_prod_spd_bd[400]" => Self::Cuisine,
            "manu_formula_spd&dorm&lv[000]" => Self::DormGold,
            "manu_formula_spd&cost_bd[100]" => Self::RhineGold,
            "manu_prod_spd_bd[300]" => Self::Fireworks { unit: 3, bonus: 1 },
            "manu_prod_spd_train&lv[000]" => Self::Training,
            "manu_token_prod_spd[010]" => Self::Platforms(10),
            "manu_token_prod_spd[000]" => Self::Platforms(5),
            "manu_prod_spd&fraction[000]" => Self::ReserveTeam,
            "manu_formula_spd_P[000]" => Self::Gummy,
            "manu_prod_spd_bd[200]" => Self::Fireworks { unit: 5, bonus: 1 },
            "manu_prod_spd_bd[201]" => Self::Fireworks { unit: 5, bonus: 2 },
            "manu_formula_spd&cost_bd[000]" => Self::BlacksteelGold,
            "manu_prod_spd_bd[110]" => Self::Robots(8),
            "manu_prod_spd_bd[100]" => Self::Robots(16),
            "manu_prod_spd_variable3[000]" => Self::Bubble,
            "manu_prod_spd_bd[010]" => Self::Thought(1),
            "manu_prod_spd_bd[000]" => Self::Thought(2),
            "manu_prod_spd_variable2[000]" => Self::Copy,
            "manu_bd_to_bd[000]"
            | "manu_constrLv[000]"
            | "manu_prod_spd_bd_n1[000]"
            | "manu_cost_all[000]" => Self::Support,
            "manu_cost[000]" => Self::TeamCost,
            "manu_prod_spd_variable[000]" => Self::Capacity,
            _ => Self::General,
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(in crate::skills) enum Power {
    #[default]
    General,
    Makoto,
    DormLevels,
    Rhine,
    Support,
    Drones,
    Laterano,
    Kaltsit,
    Platform,
    Logos,
}
impl Power {
    pub(super) fn compile(id: &str) -> Self {
        match id {
            "power_rec_spd_P2[999]" => Self::Makoto,
            "power_rec_spd&dorm&lv[000]" => Self::DormLevels,
            "power_rec_rhine[000]" => Self::Rhine,
            "power_count[000]"
            | "power_prod_spd_P[000]"
            | "power_rec_spd&cost[010]"
            | "power_rec_spd&cost[000]" => Self::Support,
            "power_rec_drone[000]" => Self::Drones,
            "power_rec_spd_ext&faction[000]" => Self::Laterano,
            "power_rec_spd_P[000]" => Self::Kaltsit,
            "power_rec_spd_ext&tag[000]" => Self::Platform,
            "power_rec_spd_P[001]" => Self::Logos,
            _ => Self::General,
        }
    }
}
