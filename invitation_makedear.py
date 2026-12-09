"""Read public MakeDear wedding fields from Nuxt's serialized state."""
import datetime as dt
import json
import re
from urllib.parse import urlsplit

TOKEN = r'"(?:\\.|[^"\\])*"|[A-Za-z_$][\w$]*|-?\d+(?:\.\d+)?|[^\s]'
PAIRS = {'{': '}', '[': ']', '(': ')'}


def value_end(tokens, start):
    stack = []
    for index in range(start, len(tokens)):
        token = tokens[index]
        if token in (',', '}', ']', ')') and not stack:
            return index
        if token in PAIRS:
            stack.append(PAIRS[token])
        elif stack and token == stack[-1]:
            stack.pop()
    return len(tokens)


def values(tokens, start):
    index = start
    while index < len(tokens) and tokens[index] not in ('}', ']', ')'):
        end = value_end(tokens, index)
        yield tokens[index:end]
        index = end + 1


def properties(tokens):
    return {item[0]: item[2:] for item in values(tokens, 1)
            if len(item) >= 3 and item[1] == ':'} if tokens[:1] == ['{'] else {}


def literals(script):
    match = re.search(r'window\.__NUXT__\s*=\s*\(function\(([\w$,]*)\)\{', script)
    arguments = re.search(r'\}\((.*)\)\);\s*$', script, re.S)
    if not match or not arguments:
        return {}
    tokens = re.findall(TOKEN, arguments[1])
    return dict(zip(match[1].split(','), values(tokens, 0)))


def fields(source, tree):
    slug = re.fullmatch(r'/mcard/view/([A-Za-z0-9_-]{2,64})/?', urlsplit(source).path)
    if not slug:
        return None
    for script in tree.xpath('//script/text()'):
        start = re.search(r'\b_dirtyFlags:\[\],editor:\{', script)
        if start and 'window.__NUXT__' in script:
            break
    else:
        return None
    aliases = literals(script)
    if not aliases:
        return None
    tokens = re.findall(TOKEN, script[start.end()-1:])
    editor = properties(tokens[:value_end(tokens, 0)])

    def scalar(tokens):
        if len(tokens) == 1 and tokens[0] in aliases:
            tokens = aliases[tokens[0]]
        if len(tokens) != 1:
            return None
        try:
            return json.loads(tokens[0])
        except ValueError:
            return None

    def text(tokens):
        result = scalar(tokens)
        return result.strip() if isinstance(result, str) else ''

    def child(obj, key):
        return properties(obj.get(key, []))

    def get(obj, key):
        return text(obj.get(key, []))

    def name(person):
        return get(person, 'lastName') + get(person, 'firstName') or get(person, 'name')

    basic = child(editor, 'basic')
    day = child(basic, 'date')
    try:
        when = dt.datetime(*(scalar(day.get(key, [])) for key in ('year', 'month', 'date', 'hour', 'minute')))
    except (ValueError, TypeError):
        return None
    participants = {}
    for tokens in values(basic.get('participants', []), 1):
        participant = properties(tokens)
        participants[get(participant, 'role')] = name(participant)

    family = child(editor, 'family')
    families = []
    for role, key in (('groom', 'man'), ('bride', 'woman')):
        person = child(family, key)
        parents = []
        for parent_key in ('father', 'mother'):
            parent = child(person, parent_key)
            if parent_name := name(parent):
                parents.append(('故 ' if scalar(parent.get('died', [])) is True else '') + parent_name)
        relation = (get(person, 'customRelationName') if scalar(person.get('useCustomRelation', [])) is True
                    else get(child(person, 'relation'), 'name'))
        families.append(('·'.join(parents), relation, participants.get(role) or get(person, 'name')))

    map_info = child(editor, 'map')
    venue = ' '.join(dict.fromkeys(filter(None, (get(basic, 'place'), get(basic, 'placeDetail'),
                                                 get(map_info, 'addressDetailAdd')))))
    main = child(editor, 'main')
    main_image = child(child(child(child(main, 'schemaData'), 'values'), 'mainImage'), 'upload')
    gallery = child(editor, 'gallery')
    pictures = [main_image, child(main, 'image')]
    pictures.extend(properties(item) for item in values(gallery.get('pictures', []), 1))
    photos = []
    for picture in pictures:
        for key in ('srcDisplay', 'srcOriginal'):
            image = get(picture, key)
            url = urlsplit(image)
            if (url.scheme == 'https' and re.fullmatch(r'cdn\d+\.makedear\.com', url.netloc)
                    and url.path.startswith('/invitations/permanent/' + slug[1] + '/')):
                photos.append(image)
                break
    return when.strftime('%Y-%m-%d %H:%M'), venue, get(map_info, 'address'), families, photos
