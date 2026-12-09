"""Current selling prices for the stable own-checkout URL slots."""
import re

WEIGHT = re.compile(r'(?<!\d)(10|20|30)\s*(?:kg|㎏|키로|킬로)', re.I)
PREMIUM_PRICE = 110000
UPGRADE_TOTALS = {20: 170000, 30: 220000}
OWN_ORDER = re.compile(r'/i/[a-f0-9]{32}/(?:93500|99000)/order$')


def current_base(amount):
    return PREMIUM_PRICE if amount in (99000, 120000) else amount


def apply(product, slot):
    old_base = product.get('price')
    if (str(slot), old_base) not in {('93500', 93500), ('99000', 99000), ('99000', 120000), ('99000', PREMIUM_PRICE)}:
        return product
    base = current_base(old_base)
    if "groups" not in product:
        return {**product, "price": base}
    groups = []
    for group in product['groups']:
        if group['label'] != '상품 선택':
            groups.append(group)
            continue
        choices = {}
        for code, choice in group['choices'].items():
            weight = WEIGHT.search(choice['label'])
            if weight and int(weight[1]) in UPGRADE_TOTALS:
                choice = {**choice, 'amount': UPGRADE_TOTALS[int(weight[1])] - base}
            choices[code] = choice
        groups.append({**group, 'choices': choices})
    return {**product, 'price': base, 'groups': groups}


def public_copy(text, slot, order_url):
    if str(slot) == '99000' and OWN_ORDER.search(order_url or ''):
        return re.sub(r'(쌀빛그림화환 (?:주문|신청)하기|쌀빛그림화환 안내|화환 안내(?:🌾)?) · (?:99,000|120,000)원',
                      rf'\g<1> · {PREMIUM_PRICE:,}원', text)
    return text
