"""A shared tip per day, keyed to the family's care date."""

FDA = ("美国 FDA", "https://www.fda.gov/animal-veterinary/animal-health-literacy/tips-safe-handling-pet-food-and-treats")
AVMA = ("美国兽医协会", "https://ebusiness.avma.org/files/productdownloads/mcm-client-brochures-pet-ownership-2024.pdf")
ID = ("美国兽医协会", "https://avma.org/microchipping-animals-faq")
TRAINING = ("美国兽医动物行为学会", "https://avsab.org/what-are-reward-based-training-methods-for-dogs-and-cats/")
HOME = ("英国防止虐待动物协会", "https://www.rspca.org.uk/adviceandwelfare/pets/dogs/environment")
COMPANY = ("英国防止虐待动物协会", "https://www.rspca.org.uk/adviceandwelfare/pets/dogs/training/leftalone")
OWNERSHIP = ("美国兽医协会", "https://ebusiness.avma.org/files/productdownloads/responsible-pet-ownership-englishcolor.pdf")
HANDOFF = ("美国兽医协会", "https://avma.org/resources/pet-owners/emergencycare/whos-charge-your-animals-care-while-youre-away")
DISHES = ("美国 FDA", "https://www.fda.gov/media/75722/download")

TIPS = (
    ("吃完顺手洗食碗", "喂完 EJ，把食碗和用过的量勺洗干净，晾干后再收起来。", FDA),
    ("做对了就给奖励", "练习坐下或等待时，EJ 做到后及时给个奖励。表扬或者它喜欢的玩具也可以。", TRAINING),
    ("检查名牌上的号码", "看看 EJ 名牌上的联系电话是否还在使用。如果装了芯片，也记得更新登记的联系方式。", ID),
    ("留个安静的小角落", "给 EJ 留一个安静、干燥的休息处，让它想独处时随时能过去。", HOME),
    ("遛狗包放几只拾便袋", "把备用拾便袋和牵引绳放在一起，出门前拿上，回来后补齐。", OWNERSHIP),
    ("给照护人留一张清单", "临时请人照顾 EJ 时，提前写好喂食、散步习惯和常用兽医的联系方式。", HANDOFF),
    ("量勺和食碗分开用", "给 EJ 盛粮时用专门的量勺，食碗留着吃饭，每次用完把量勺洗干净。", FDA),
    ("运动按 EJ 的状态来", "安排散步和游戏时，考虑 EJ 的年龄、身体状态和当天的精神。活动强度有疑问时，可以问熟悉它的兽医。", AVMA),
    ("换水也洗一下碗", "倒掉旧水后，把碗洗干净再加新水，顺便看看碗沿有没有残渣。", DISHES),
    ("独处练习从短时间开始", "如果要练习独处，先从 EJ 能放松的短时间开始。平静时可以用玩具或表扬奖励。", COMPANY),
    ("选一个适合 EJ 的玩具", "挑适合 EJ 体型和玩法的狗玩具。发现玩具破损或有零件松动时，先收起来。", HOME),
    ("准备一份随手可取的外出包", "把牵引绳、拾便袋、兽医联系方式等集中放好，需要临时出门时更容易找齐。", OWNERSHIP),
    ("保留狗粮原包装", "分装干粮时把原袋保留下来，上面有批号和保质期。知道批号后，遇到质量问题也容易核对。", FDA),
    ("把想问兽医的事先记下来", "体检前把这段时间观察到的饮食、作息和行为变化记在一起，见面时更容易讲清楚。", AVMA),
    ("出门前检查牵引绳", "看看扣件和绳身是否完好，再带 EJ 出门。", OWNERSHIP),
    ("把喜欢的游戏告诉家人", "记下 EJ 最喜欢的玩具、玩法和散步习惯，家人轮流照顾时也能延续它熟悉的节奏。", HANDOFF),
)


def daily_tip(day):
    title, body, (publisher, source_url) = TIPS[day.toordinal() % len(TIPS)]
    return {"title": title, "body": body, "publisher": publisher, "source_url": source_url}
