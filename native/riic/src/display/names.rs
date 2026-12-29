use crate::{catalog::GameData, model::*};
use std::fmt::Write;

/// Primary sort order for the characters used in the bundled operator names.
/// This is the zh-CN ICU 78 collation of the distinct characters, which lets
/// headless builds order equal work fractions without a runtime ICU library.
const ALPHABET: &str = concat!(
    "-.·012²347阿埃艾爱安暗奥八白百柏摆拜斑半拌薄暴爆贝比笔鞭宾冰",
    "波伯卜布裁苍草查缠潮车尘陈承城澄骋斥赤充仇初川纯伺刺淬嵯达大戴黛但刀导",
    "岛道德地灯登涤荻笛蒂点电靛调迭丁冬冻都豆毒杜度渡断队多铎俄峨恩尔法幡芳",
    "菲芬丰风峰蜂夫芙复干歌格各根构古骨官光归瑰癸国果哈海寒毫号禾和河盒褐",
    "赫黑衡吽红鸿喉弧狐虎琥华怀槐踝荒煌灰喙火霍击机吉极棘迹加佳嘉贾假坚缄锏",
    "简见键匠椒角搅孑杰洁结截金进烬惊境镜啾九酒矩君卡凯可克刻客空苦傀拉菈蜡来",
    "莱兰蓝澜狼琅劳老乐雷蕾理鲤历丽利栎砾莉炼恋良烈猎裂林临琳麟凛灵铃翎聆令",
    "流柳龙鲁陆录鹿露旅律绿掠伦纶罗萝逻洛落马玛麦满芒毛玫莓梅门迷谜米秘蜜棉",
    "面苗明溟谬谟摩魔末沫莫默缪钼睦慕暮纳娜内能妮尼泥霓年娘酿涅怒诺欧帕泡佩",
    "普齐骑麒绮铅枪桥切琴青清顷泉蚺人仁忍刃葚日绒蓉熔锐若萨塞赛三桑色瑟森沙",
    "砂莎鲨山珊闪哨舌蛇慑深什神生圣师诗狮石时蚀食史使士视弑守兽书黍双霜水丝",
    "司思斯死四寺松送颂苏塑溯酸燧隼索塔苔泰檀糖桃特提缇天填铁汀霆桐图屠团推",
    "托陀丸万王旺望威微薇维尾苇温乌巫芜武夕西希稀锡曦隙瑕夏弦现香箱祥响消鸮",
    "霄小晓蝎协撷械心辛新信星行杏熊休絮雪寻旬巡讯桠牙崖雅亚娅烟言岩炎盐宴焰",
    "洋仰遥药耀耶野业叶夜伊医义异因音银引隐英莺影幽由有祐余予羽雨狱御员源远",
    "愿约月岳跃云陨葬早斩战折哲蛰者真阵正之知止枳至雉重烛铸箸浊濯子梓鬃奏罪",
    "左aAcCeEfFGhHilLMnNoOPrRsStTuUWX",
);

pub(super) fn sort_key(name: &str) -> Vec<usize> {
    name.chars()
        .map(|c| ALPHABET.find(c).unwrap_or(ALPHABET.len() + c as usize))
        .collect()
}

pub(super) fn avatar(game: &GameData, id: &str) -> String {
    let name = if id.starts_with("mower-dorm-filler:") {
        "Free"
    } else {
        game.resolve(id)
            .filter(|&op| game.id(op) == id)
            .map_or(id, |op| game.name(op))
    };
    let mut url = String::from("/avatar/");
    for b in name.bytes() {
        if b.is_ascii_alphanumeric() || b";,/?:@&=+$#-_.!~*'()".contains(&b) {
            url.push(b as char);
        } else {
            write!(url, "%{b:02X}").unwrap();
        }
    }
    url.push_str(".webp");
    url
}

pub(super) fn facility(r: Room, kind: Kind) -> String {
    match r {
        CENTRAL => "控制中枢".into(),
        MEETING => "会客室".into(),
        FACTORY => "加工站".into(),
        CONTACT => "办公室".into(),
        TRAIN => "训练室".into(),
        RECYCLE => "回收站".into(),
        r if dorm(r) => format!("宿舍{}", r - DORM + 1),
        _ => {
            let name = match kind {
                Kind::Manufacture => " (制造站)",
                Kind::Trading => " (贸易站)",
                Kind::Power => " (发电站)",
                _ => "",
            };
            format!("B{}0{}{name}", (r - OUTPUT) / 3 + 1, (r - OUTPUT) % 3 + 1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bundled_names_have_sort_keys() {
        let game = GameData::bundled().unwrap();
        for op in &game.ops {
            assert!(
                op.name.chars().all(|c| ALPHABET.contains(c)),
                "Update zh-CN alphabet for {}",
                op.name
            );
        }
    }
}
