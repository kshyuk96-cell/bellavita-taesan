"""Pure recipient projection from immutable checkout purchase details."""
import re

_RELATIONS = ('외조모상','외조부상','배우자상','장모상','장인상','빙모상','빙부상',
              '모친상','부친상','조모상','조부상','자녀상','부군상','형제상','자매상','아들상','딸상')
_RELATION = '(?:' + '|'.join(_RELATIONS) + ')'
_SUBJECT = re.compile(r'[^·\r\n]{1,120}님(?:\s+' + _RELATION + r')?')
_CANONICAL = re.compile(r'[^·\r\n]{1,120}님\s+' + _RELATION)
_PLACEHOLDERS = frozenset(('확인필요','받는분확인필요'))


def valid_recipient(value):
    return isinstance(value, str) and bool(value.strip()) and re.sub(r'\s+', '', value) not in _PLACEHOLDERS


def option_recipient(details):
    for item in details.get('options') or []:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        label, value = item
        if re.sub(r'\s+', '', str(label)) in ('받으시는분', '받는분') and valid_recipient(value):
            return value
    return ''


def memorial_subject(details):
    title = str(details.get('title') or '')
    subject = title.partition('·')[0].strip()
    return subject if _SUBJECT.fullmatch(subject) else ''


def is_memorial(details):
    if details.get('kind') == 'memorial':
        return True
    if details.get('kind') in ('wedding', 'event'):
        return False
    for item in details.get('options') or []:
        if isinstance(item, (list, tuple)) and len(item) == 2 and re.sub(r'\s+', '', str(item[0])) == '근조문구':
            return True
    title = str(details.get('title') or '')
    if re.search('부고|근조', title):
        return True
    subject, separator, venue = title.partition('·')
    return bool(separator and _CANONICAL.fullmatch(subject.strip()) and re.search('장례|추모|빈소', venue))


def recipient(details):
    selected = option_recipient(details)
    if selected:
        return selected
    if valid_recipient(details.get('recipient')):
        return details['recipient']
    return memorial_subject(details) if is_memorial(details) else ''


def project(details):
    """Never mutate stored details; explicit values and later staff overlays win."""
    result = dict(details)
    selected = recipient(details)
    if selected:
        result['recipient'] = selected
    if is_memorial(details):
        result['kind'] = 'memorial'
    return result
