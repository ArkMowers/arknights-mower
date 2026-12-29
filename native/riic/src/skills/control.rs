//! Remote control center effects that depend on presence or a specific
//! unlocked skill. A provider can grant both, and several operators may
//! grant the same effect. Aggregate only the awake occupants each time.

use crate::catalog::Operator;

#[derive(Clone, Copy)]
pub(super) enum Support {
    Jessica,
    Sakiko,
    SakikoGold,
    Viviana,
    VivianaKnights,
    Gladiia,
    GladiiaElite,
    Flametail,
    Gnosis,
    GnosisTrade,
    Wisadel,
    Umiri,
    Delphine,
    SilverAsh,
    SilverAshTrade,
    Eunectes,
    Ash,
    Orchid,
}

#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]
pub(super) struct ControlEffects(u32);

impl ControlEffects {
    pub fn compile(op: &Operator, has: impl Fn(&str) -> bool) -> Self {
        use Support::*;
        let mut mask = 0;
        let mut flag = |effect: Support, applies: bool| {
            if applies {
                mask |= 1 << effect as u32
            }
        };
        match op.char_id.as_str() {
            "char_1034_jesca2" => flag(Jessica, has("control_bd_spd[000]")),
            "char_4182_oblvns" => {
                flag(Sakiko, true);
                flag(SakikoGold, has("control_prod_bd_spd[010]"));
            }
            "char_4098_vvana" => {
                flag(Viviana, true);
                flag(VivianaKnights, has("control_prod_fraction[000]"));
            }
            "char_474_glady" => {
                flag(Gladiia, has("control_mp_aegir2[000]"));
                flag(GladiiaElite, has("control_mp_aegir2[010]"));
            }
            "char_420_flamtl" => flag(Flametail, has("control_mp_psk[000]")),
            "char_206_gnosis" => {
                flag(Gnosis, true);
                flag(GnosisTrade, has("control_tra_limit&spd[000]"));
            }
            "char_1035_wisdel" => flag(Wisadel, true),
            "char_4186_tmoris" => flag(Umiri, has("control_tra_limit&spd2[000]")),
            "char_1045_svash2" => flag(SilverAsh, true),
            "char_416_zumama" => flag(Eunectes, has("control_pow_bot[000]")),
            "char_456_ash" => flag(Ash, has("control_mp_bd[000]")),
            "char_1048_orchd2" => flag(Orchid, true),
            _ => (),
        }
        // These predicates use display names in the reference.
        flag(SilverAshTrade, op.name == "凛御银灰");
        flag(
            Delphine,
            op.name == "戴菲恩" && has("control_tra_limit&spd[010]"),
        );
        Self(mask)
    }
    pub fn include(&mut self, effects: Self) {
        self.0 |= effects.0
    }
    pub fn has(self, effect: Support) -> bool {
        self.0 & (1 << effect as u32) != 0
    }
}
