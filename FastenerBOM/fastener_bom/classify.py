"""Recognise fasteners and bearings from a component's name, part number and
description. Pure Python (no Fusion API) so it can be tested outside Fusion.

Fusion has no "this is a fastener" flag: parts from Insert > Fastener carry the
standard in their name ("Hexagon Nut DIN 6924 - M3 x 0.5 Steel 6 Plain"),
McMaster-Carr parts a description ("... Socket Head Screw"), and imported parts
whatever the vendor called them ("Bearing_623ZZ", "M20X30"). So the type is
found by keywords, standard numbers and size patterns, checked in order: the
first type that matches wins.
"""
import re

SCREW, NUT, WASHER, BEARING = 'Screw / Bolt', 'Nut', 'Washer', 'Bearing'
INSERT, STANDOFF, PIN, RING = 'Threaded insert', 'Standoff', 'Pin', 'Retaining ring'
RIVET, OTHER = 'Rivet', 'Other fastener'
NONE = 'Not a fastener'

TYPES = [SCREW, NUT, WASHER, BEARING, INSERT, STANDOFF, PIN, RING, RIVET, OTHER]

# Size patterns (on text with '_' turned into spaces).
_METRIC   = r'(?<![A-Za-z0-9.])M\d{1,2}(?:[.,]\d+)?(?:\s*[xX×]\s*\d+(?:[.,]\d+)?)?(?![\d.])'
_METRIC_L = r'(?<![A-Za-z0-9.])M\d{1,2}(?:[.,]\d+)?\s*[xX×]\s*\d+(?:[.,]\d+)?(?![\d.])'
_IMPERIAL = (r'(?<![\w/.,-])(?:#\d{1,2}|\d{1,2}/\d{1,2})\s*-\s*\d{2,3}(?![\w.])'
             r'(?:\s*[xX×]\s*\d+(?:[./]\d+)?(?: \d/\d+)?"?)?')
_BEARING  = (r'(?<![A-Za-z0-9])(?:(?:S?MR|S?F|MF|SF)?\d{2,5}[- ]?'
             r'(?:ZZ|2Z|2RS|2RSH|2RS1|RS|Z|DDU|LLU|LLB|2RZ|RZ|VV)'
             r'|LM\d{1,2}(?:L|LUU|UU|AJ|OP)'
             r'|(?:KFL|KP|UCP|UCF|UCFL|KFL)\d{2,4}'
             r'|(?:HK|NK|NA)\d{3,5})(?![A-Za-z0-9])')

_STD = lambda *nums: r'|'.join(r'\b' + n.replace(' ', r'\s?') + r'(?!\d)' for n in nums)

# (type, pattern, needs a metric size as well)
_RULES = [
    (NONE, r'\bpin ?header|\bheader\b|\bconnector\b|\bjst\b|\bpcb\b', False),
    (BEARING, r'\bbearings?\b|\bbushings?\b|\bkugellager|\bwälzlager|\blager\b|\bthrust ball|'
              r'\blinear bearing|\bpillow block|\bflange bearing|\bigus\b|\biglidur|' + _BEARING, False),
    (INSERT, r'heat[- ]?set|threaded insert|\bhelicoil|\brivnut|\bnutsert|\bgewindeeinsatz|'
             r'\beinpressmutter|\beinschmelzmutter|\binserts?\b', False),
    (RING, r'\bcirclips?\b|retaining ring|snap ring|\be-?clips?\b|\bseeger|\bsicherungsring|'
           r'\bsicherungsscheibe|' + _STD('DIN 471', 'DIN 472', 'DIN 6799', 'ISO 8752'), False),
    (WASHER, r'\bwashers?\b|\bunterlegscheibe|\bscheibe\b|\bfederring|' +
             _STD('ISO 7089', 'ISO 7090', 'ISO 7091', 'ISO 7092', 'ISO 7093', 'ISO 7094',
                  'DIN 125', 'DIN 126', 'DIN 127', 'DIN 433', 'DIN 440', 'DIN 6798',
                  'DIN 9021', 'DIN 6916', 'DIN 7349', 'DIN 988', 'NFE 25-514'), False),
    (NUT, r'\bnuts?\b|\bmuttern?\b|\bnyloc|\bhex ?nut|\bt-?nut|\bwing ?nut|' +
          _STD('DIN 934', 'DIN 936', 'DIN 439', 'DIN 557', 'DIN 562', 'DIN 917', 'DIN 980',
               'DIN 982', 'DIN 985', 'DIN 986', 'DIN 1587', 'DIN 6923', 'DIN 6924', 'DIN 6926',
               'DIN 6927', 'DIN 315', 'DIN 1816', 'ISO 4032', 'ISO 4033', 'ISO 4034',
               'ISO 4035', 'ISO 4161', 'ISO 7040', 'ISO 7042', 'ISO 8673', 'ISO 10511',
               'ISO 10512', 'ISO 10663'), False),
    (STANDOFF, r'\bstandoffs?\b|\babstandsbolzen|\bdistanzbolzen|\bdistanzhülse|\bhex spacer', False),
    (STANDOFF, r'\bspacers?\b', True),
    (PIN, r'\bdowels?\b|dowel pin|parallel pin|spring pin|roll pin|cotter pin|clevis pin|'
          r'split pin|\bzylinderstift|\bspannstift|\bpassstift|\bsplint\b|' +
          _STD('ISO 2338', 'ISO 8734', 'ISO 8735', 'ISO 8752', 'ISO 1234', 'ISO 2340', 'ISO 2341',
               'DIN 6325', 'DIN 7', 'DIN 1481', 'DIN 94', 'DIN 1444', 'DIN 7346'), False),
    (RIVET, r'\brivets?\b|\bniete?n?\b|\bblindniet|' + _STD('ISO 15977', 'ISO 15983', 'DIN 7337'), False),
    (SCREW, r'\bscrews?\b|\bbolts?\b|\bschrauben?\b|\bset ?screw|\bgrub ?screw|\bmadenschraube|'
            r'\bgewindestift|threaded rod|\bgewindestange|\bstud\b|\bSHCS\b|\bBHCS\b|\bFHCS\b|'
            r'\bSHC\b|\bthumb ?screw|\bshoulder ?screw|' +
            _STD('ISO 4762', 'ISO 4014', 'ISO 4017', 'ISO 4018', 'ISO 7380', 'ISO 10642',
                 'ISO 7045', 'ISO 7046', 'ISO 7047', 'ISO 7049', 'ISO 7050', 'ISO 14579',
                 'ISO 14580', 'ISO 14581', 'ISO 14583', 'ISO 14584', 'ISO 1207', 'ISO 1580',
                 'ISO 2009', 'ISO 2010', 'ISO 4026', 'ISO 4027', 'ISO 4028', 'ISO 4029',
                 'ISO 8676', 'ISO 8765', 'ISO 15071', 'ISO 15072', 'DIN 912', 'DIN 931',
                 'DIN 933', 'DIN 7991', 'DIN 7985', 'DIN 7984', 'DIN 7380', 'DIN 965',
                 'DIN 963', 'DIN 966', 'DIN 964', 'DIN 84', 'DIN 85', 'DIN 913', 'DIN 914',
                 'DIN 915', 'DIN 916', 'DIN 7981', 'DIN 7982', 'DIN 7983', 'DIN 7500',
                 'DIN 6912', 'DIN 6921', 'DIN 603', 'DIN 975', 'DIN 976', 'DIN 444',
                 'ASME B18.3', 'ANSI B18.3', 'ASME B18.6', 'ANSI B18.6'), False),
    # A bare thread size with a length ("M3x10", "#4-40 x 1/4") is a screw.
    (SCREW, _METRIC_L + '|' + _IMPERIAL, False),
    # A standard number plus a thread size, but no known type.
    (OTHER, r'\b(?:ISO|DIN|ANSI|ASME|JIS|GB/?T)\s?[\d.]+', True),
]
_RULES = [(t, re.compile(p, re.I), need) for t, p, need in _RULES]

# What the rules above check, for the dialog. Keep in step with _RULES.
CHECKS = [
    ('Skipped first', 'pin header, header, connector, JST, PCB'),
    (BEARING, 'bearing, bushing, Kugellager, Lager, pillow block, igus/iglidur; '
              'codes like 623ZZ, 608-2RS, MR105ZZ, F623ZZ, LM8UU, KFL08, KP08, UCP204, HK0810'),
    (INSERT, 'heat-set, threaded insert, insert, Helicoil, rivnut, nutsert, Gewindeeinsatz, '
             'Einpressmutter'),
    (RING, 'circlip, retaining ring, snap ring, e-clip, Seeger, Sicherungsring; '
           'DIN 471, 472, 6799, ISO 8752'),
    (WASHER, 'washer, Unterlegscheibe, Scheibe, Federring; '
             'ISO 7089-7094, DIN 125, 126, 127, 433, 440, 6798, 9021, 6916, 7349, 988'),
    (NUT, 'nut, Mutter, nyloc, hex nut, T-nut, wing nut; DIN 934, 936, 439, 557, 562, 917, '
          '980, 982, 985, 986, 1587, 6923, 6924, 6926, 6927, 315, 1816; ISO 4032-4035, 4161, '
          '7040, 7042, 8673, 10511, 10512, 10663'),
    (STANDOFF, 'standoff, Abstandsbolzen, Distanzbolzen, Distanzhülse, hex spacer; '
               'spacer only together with a thread size (Spacer M3x8)'),
    (PIN, 'dowel, parallel / spring / roll / cotter / clevis / split pin, Zylinderstift, '
          'Spannstift, Passstift, Splint; ISO 2338, 8734, 8735, 1234, 2340, 2341; '
          'DIN 6325, 7, 1481, 94, 1444, 7346'),
    (RIVET, 'rivet, Niet, Blindniet; ISO 15977, 15983, DIN 7337'),
    (SCREW, 'screw, bolt, Schraube, set/grub screw, Madenschraube, Gewindestift, threaded rod, '
            'stud, SHCS, BHCS, FHCS, thumb screw, shoulder screw; ISO 4762, 4014, 4017, 7380, '
            '10642, 7045, 14579, 14580, 4026-4029 and more; DIN 912, 931, 933, 7991, 7985, '
            '7984, 7380, 965, 84, 913-916, 7981, 7500, 6912 and more; ASME/ANSI B18.3, B18.6'),
    (SCREW, 'or a thread size with a length and no other match: M3x10, M2.5 x 6, '
            '#4-40 x 1/2", 1/4-20 x 3/4'),
    (OTHER, 'a standard number (ISO, DIN, ANSI, ASME, JIS, GB/T) together with a metric thread size'),
]
_METRIC_RE   = re.compile(_METRIC, re.I)
_METRIC_L_RE = re.compile(_METRIC_L, re.I)
_IMPERIAL_RE = re.compile(_IMPERIAL, re.I)
_BEARING_RE  = re.compile(_BEARING, re.I)
_MM_RE       = re.compile(r'(?<![\w.])\d+(?:[.,]\d+)?\s?mm\b', re.I)
_METRIC_PL_RE = re.compile(r'(?<![A-Za-z0-9.])M(\d{1,2}(?:[.,]\d+)?)\s*[xX×]\s*[0-3](?:[.,]\d+)?'
                           r'\s*[xX×]\s*(\d+(?:[.,]\d+)?)(?![\d.])', re.I)
_LONG_RE     =re.compile(r'(\d+(?:[.,]\d+)?)\s?mm\s+long\b', re.I)
_DIMS_RE     = re.compile(r'(?<![\w.,])\d+(?:[.,]\d+)?\s*[xX×]\s*\d+(?:[.,]\d+)?(?![\w.,])')

# Descriptions that exporters fill in and that say nothing.
_JUNK_DESC = {'', 'not specified', 'step ap214', 'step ap203', 'step ap242',
              'open cascade model', 'open cascade step translator'}
_TIMESTAMP = re.compile(r'^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}-\d+$')


def clean_name(name):
    """Component name without Fusion's copy and version suffixes:
    'Washer 3mm (2)' / 'Washer 3mm v4' -> 'Washer 3mm'."""
    n = name.strip()
    while True:
        m = re.match(r'^(.*?)\s*(?:\(\d+\)|\bv\d+|\(Mirror\))$', n, re.I)
        if not m or not m.group(1):
            return n
        n = m.group(1).strip()


_MCMASTER = re.compile(r'^\d{4,5}[A-Z]\d{1,4}$', re.I)


def looks_like_part_number(name):
    """A name that is only a McMaster-Carr number (91290A115) says nothing
    about the part, so its part number and description must be read."""
    return bool(_MCMASTER.match(clean_name(name)))


def useful_part_number(name, part_number):
    """The part number if it adds something to the name (not a copy of the
    name, not one of Fusion's import timestamps)."""
    pn = (part_number or '').strip()
    if not pn or _TIMESTAMP.match(pn) or clean_name(pn).lower() == clean_name(name).lower():
        return ''
    return pn


def useful_description(desc):
    d = (desc or '').strip()
    return '' if d.lower() in _JUNK_DESC else d


def _text(name, part_number, description):
    parts = [clean_name(name), useful_part_number(name, part_number), useful_description(description)]
    return ' '.join(p for p in parts if p).replace('_', ' ')


def classify(name, part_number='', description=''):
    """The fastener type of a component, or None when it is not one."""
    text = _text(name, part_number, description)
    for kind, rx, need_size in _RULES:
        if rx.search(text) and (not need_size or _METRIC_RE.search(text)):
            return None if kind == NONE else kind
    return None


# Head type of a screw / style of a nut: (label, pattern), first match wins.
# Words come before standard numbers; more specific heads before general ones.
_STYLES = {
    SCREW: [
        ('Set screw', r'\bset ?screw|\bgrub ?screw|\bmadenschraube|\bgewindestift|' +
                      _STD('ISO 4026', 'ISO 4027', 'ISO 4028', 'ISO 4029', 'DIN 913', 'DIN 914',
                           'DIN 915', 'DIN 916')),
        ('Threaded rod', r'threaded rod|\bgewindestange|\bstud\b|' + _STD('DIN 975', 'DIN 976')),
        ('Shoulder', r'\bshoulder|' + _STD('ISO 7379')),
        ('Button', r'\bbutton|\bBHCS\b|\bBHSBHCS\b|\blinsenkopf|\bflachkopf|' +
                   _STD('ISO 7380', 'DIN 7380', 'ASME B18.3.4', 'ANSI B18.3.4')),
        ('Countersunk', r'\bcounter ?sunk|\bflat head|\bFHCS\b|\bsenkkopf|\bsenkschraube|' +
                        _STD('ISO 10642', 'DIN 7991', 'ISO 7046', 'ISO 7047', 'ISO 2009',
                             'ISO 2010', 'ISO 14581', 'ISO 14584', 'ISO 15065', 'DIN 963',
                             'DIN 964', 'DIN 965', 'DIN 966', 'DIN 7982', 'DIN 7983',
                             'ASME B18.3.5', 'ANSI B18.3.5')),
        ('Socket head', r'\bsocket head|\bcap screw|\bSHCS\b|\bzylinderkopf|\binnensechskant|' +
                        _STD('ISO 4762', 'DIN 912', 'ISO 21269', 'ASME B18.3', 'ANSI B18.3')),
        ('Low socket head', _STD('DIN 7984', 'DIN 6912')),
        ('Flange', r'\bflange|\bflansch|' + _STD('ISO 4162', 'ISO 15071', 'ISO 15072', 'DIN 6921')),
        ('Hex', r'\bhex(?:agon)? (?:head|bolt|screw)|\bsechskantschraube|' +
                _STD('ISO 4014', 'ISO 4017', 'ISO 4018', 'ISO 8676', 'ISO 8765', 'DIN 931',
                     'DIN 933', 'DIN 558', 'DIN 960', 'DIN 961')),
        ('Pan head', r'\bpan head|\bpan\b|\bflachrundkopf|' +
                     _STD('ISO 7045', 'ISO 14583', 'ISO 1580', 'DIN 7985', 'DIN 7981', 'DIN 85')),
        ('Cheese head', r'\bcheese|' + _STD('ISO 1207', 'ISO 14580', 'ISO 14579', 'DIN 84')),
        ('Thumb screw', r'\bthumb ?screw|\brändelschraube|' + _STD('DIN 464', 'DIN 653')),
        ('Socket head', r'\bsocket\b|\ballen\b'),
        ('Hex', r'\bhex\b|\bhexagon\b'),
    ],
    NUT: [
        ('Nyloc', r'\bnyloc|\bnylon insert|\bnon-?metallic insert|\bprevailing torque|'
                  r'\bself-?locking|\bstoppmutter|\bsicherungsmutter|' +
                  _STD('DIN 985', 'DIN 982', 'DIN 6924', 'ISO 10511', 'ISO 7040', 'ISO 10512')),
        ('All-metal lock', _STD('DIN 980', 'ISO 7042', 'ISO 7719')),
        ('Flange', r'\bflange|\bflansch|' + _STD('DIN 6923', 'DIN 6926', 'DIN 6927', 'ISO 4161',
                                                 'ISO 10663', 'ISO 12125', 'ISO 12126')),
        ('Thin / jam', r'\bthin\b|\bjam\b|\blow\b|\bflach|' + _STD('DIN 439', 'DIN 936', 'ISO 4035',
                                                                    'ISO 4036', 'ISO 8675')),
        ('Square', r'\bsquare|\bvierkant|' + _STD('DIN 557', 'DIN 562')),
        ('Cap / dome', r'\bcap nut|\bacorn|\bdome|\bhutmutter|' + _STD('DIN 1587', 'DIN 917')),
        ('Wing', r'\bwing|\bflügel|' + _STD('DIN 315')),
        ('T-nut', r'\bt-?nut|\bt-slot|\bnutenstein|' + _STD('DIN 508')),
        ('Coupling', r'\bcoupling|\blong nut|\bverbindungsmutter|' + _STD('DIN 6334')),
        ('Hex', r'\bhex|\bsechskant|' + _STD('DIN 934', 'ISO 4032', 'ISO 4033', 'ISO 4034',
                                             'ISO 8673', 'ISO 8674')),
    ],
}
_STYLES = {k: [(label, re.compile(p, re.I)) for label, p in v] for k, v in _STYLES.items()}

STYLE_CHECKS = [
    (f'{SCREW} head', ', '.join(dict.fromkeys(l for l, _ in _STYLES[SCREW]))),
    (f'{NUT} style', ', '.join(dict.fromkeys(l for l, _ in _STYLES[NUT]))),
]


def style_of(kind, name, part_number='', description=''):
    """Head type of a screw ('Socket head', 'Button', 'Countersunk', ...) or
    style of a nut ('Hex', 'Nyloc', 'Flange', ...); '' when unknown or for
    other types."""
    rules = _STYLES.get(kind)
    if not rules:
        return ''
    text = _text(name, part_number, description)
    for label, rx in rules:
        if rx.search(text):
            return label
    return ''


def _norm_metric(s):
    s = re.sub(r'\s*[xX×]\s*', 'x', s.strip())
    return 'M' + s[1:].replace(',', '.')


def size_of(kind, name, part_number='', description=''):
    """Best-effort size: 'M3x10', '#4-40 x 1/4', '623ZZ', '3 mm'."""
    text = _text(name, part_number, description)
    if kind == BEARING:
        m = _BEARING_RE.search(text)
        if m:
            return m.group(0).upper().replace(' ', '')
    # "M3 x 0.5 x 25" (Fusion library: thread x pitch x length) -> M3x25
    m = _METRIC_PL_RE.search(text)
    if m:
        return f'M{m.group(1)}x{m.group(2)}'.replace(',', '.')
    m = _METRIC_L_RE.search(text) or _METRIC_RE.search(text)
    if m:
        size = _norm_metric(m.group(0))
        # "M3 x 0.5 mm Thread, 10 mm Long" (McMaster): the 0.5 is the pitch.
        long_ = _LONG_RE.search(text)
        if long_ and 'x' in size and float(size.split('x')[1]) < 4:
            size = size.split('x')[0] + 'x' + long_.group(1).replace(',', '.')
        return size
    m = _IMPERIAL_RE.search(text)
    if m:
        return re.sub(r'\s+', ' ', m.group(0).strip())
    m = _DIMS_RE.search(text)
    if m:
        return re.sub(r'\s*[xX×]\s*', 'x', m.group(0)).replace(',', '.')
    m = _MM_RE.search(text)
    if m:
        return m.group(0).replace(' ', '').replace(',', '.').replace('mm', ' mm')
    return ''
