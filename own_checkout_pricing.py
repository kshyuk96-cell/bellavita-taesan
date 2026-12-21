"""Current selling prices for the stable own-checkout URL slots."""
import re

WEIGHT = re.compile(r'(?<!\d)(10|20|30)\s*(?:kg|㎏|키로|킬로)', re.I)
PREMIUM_PRICE = 99000
MEMORIAL_PRICE = 120000
LEGACY_PREMIUM_AMOUNTS = (99000, 110000, 120000)
UPGRADE_TOTALS = {20: 170000, 30: 220000}
OWN_ORDER = re.compile(r'/i/[a-f0-9]{32}/(?:93500|99000)/order$')


def current_base(amount, kind=None):
    if amount not in LEGACY_PREMIUM_AMOUNTS:
        return amount
    return MEMORIAL_PRICE if kind == 'memorial' else PREMIUM_PRICE


def apply(product, slot):
    old_base = product.get('price')
    if (str(slot), old_base) != ('93500', 93500) and not (str(slot) == '99000' and old_base in LEGACY_PREMIUM_AMOUNTS):
        return product
    base = current_base(old_base, product.get('kind'))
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


def public_copy(text, slot, order_url, kind=None):
    if str(slot) == '99000' and OWN_ORDER.search(order_url or ''):
        return re.sub(r'((?:쌀빛그림화환|액자쌀화환) (?:주문|신청)하기|(?:쌀빛그림화환|액자쌀화환) 안내|화환 안내(?:🌾)?) · (?:99,000|110,000|120,000)원',
                      rf'\g<1> · {current_base(99000, kind):,}원', text)
    return text


def public_product_price(text, root, order_url):
    matched = re.search(r'/i/([a-f0-9]{32})/(93500|99000)/order$', order_url or '')
    if not matched:
        return text
    import checkout
    product = checkout.read(root, *matched.groups())
    if not product or not product.get('_salePriceOverride'):
        return text
    amount = f"{product['price']:,}원"
    href = re.escape(order_url)
    return re.sub(
        rf"""(<a\b[^>]*\bhref=["']{href}["'][^>]*>)(.*?)(</a>)""",
        lambda m: m[1] + re.sub(r'(?<!\d)\d{1,3}(?:,\d{3})+원', amount, m[2]) + m[3],
        text, flags=re.I|re.S,
    )
