# agent/prose_lint.py
# Chat prose lint: controlled English + length gate (SPEC-69).
#
# Pure stdlib functions. No GTK, no network, no subprocess. App-owned
# policy: defaults live here; an optional override in the app config
# dir (<get_config_dir()>/prose.json, prose-words.txt) may change
# limits and extend the lexicon, but NO project-supplied file is ever
# consulted (R-69-10) — a cloned repo cannot disable the gate.
#
# Evidence note (migration from the AST/STE-100 look-up): ASD-STE100
# is a real controlled-English standard (Issue 9, 2025-01-15) owned by
# ASD, Brussels. Its word list is copyrighted and is NOT shipped here;
# PROSE_LEXICON below is own-authored and deliberately more generous
# (PM ruling 4).

from __future__ import annotations

import dataclasses
import json
import os
import re
import unicodedata

from utils.config import get_config_dir

HARD_LIMIT_CHARS = 1000
SENTENCE_MAX_WORDS = 25
MAX_REPORTED_VIOLATIONS = 12

# ---------------------------------------------------------------- lexicon
# Own-authored, generous common-English starter set (~700 words).
# NOT the ASD-STE100 list (copyrighted; not shipped).
_LEXICON_WORDS = """
the of and a an to in is are was were be been being am do does did done
have has had having will would can could shall should may might must
i you he she it we they me him her us them my your his its our their mine
yours ours theirs this that these those there here where when why how
what who whom which whose all any both each few more most other some such
no nor not only own same so than too very just also now then once again
further out up down over under above below between through during before
after against with without within along across behind beyond plus except
but or for if while although because since unless until though whether
either neither both per via as at by from on into onto upon about above
across after again against all along among around because before behind
below beneath beside between beyond both but by concerning despite down
during except following for from in inside into like near off on onto out
outside over past regarding round since through throughout toward towards
under until unlike until upon with within without according
say says said go goes went gone come comes came get gets got make makes
made take takes took see sees saw know knows knew think thinks thought
want wants wanted look looks looked use uses used using find finds found
give gives gave tell tells told work works worked call calls called try
tries tried ask asks asked need needs needed feel feels felt become
becomes became leave leaves left put puts mean means meant keep keeps
kept let lets begin begins began seem seems seemed help helps helped
talk talks talked turn turns turned start starts started show shows
showed hear hears heard play plays played run runs ran move moves moved
live lives lived bring brings brought happen happens happened write
writes wrote provide provides provided sit sits stood lose loses lost
pay pays paid meet meets met include includes included continue continues
continued set sets learn learns learned change changes changed lead leads
led understand understands understood watch watches watched follow
follows followed stop stops stopped create creates created speak speaks
spoke read reads allow allows allowed add adds added spend spends spent
grow grows grew open opens opened walk walks walked win wins won offer
offers offered remember remembers remembered love loves loved consider
considers considered appear appears appeared wait waits waited serve
serves served die dies died send sends sent expect expects expected
build builds built stay stays stayed fall falls fell cut cuts reach
reaches reached kill kills killed remain remains remained
time year years day days way ways thing things man men woman women life
child children world school state family student students group country
problem hand part place case week company system program question night
point home water room mother area money story fact month lot right study
book eye job word words business issue side kind head house service
friend friends father power hour game line end member law car city
community name team minute idea body back figure list hearing since
parent face others level office door health person art war history party
result results reason heart moment teacher force education
good new first last long great little own other old right big high
different small large next early young important few public bad same able
to english plain short full common approved passive active simple clear
direct specific general certain sure ready easy hard strong weak free
true false real whole single double final recent current main major
minor brief precise complete entire total maximum minimum technical
human hello done character characters english sentence sentences limit
voice rewrite reply keep under over above below maybe perhaps possibly
prose broke note failed rules rule data walkers
please etc hedge hedges common word words rule rules check message text
output answer question file files code test tests report reports change
changes changed approve approves approved approval slow slowly walk walks walked walker
big biggest close closes closed run running stop stopped fast quickly
careful carefully finally first second third one two three four five
today tomorrow yesterday soon later already still yet almost quite rather
really simply probably actually finally generally normally usually
often sometimes always never ever hardly barely nearly mostly mainly
exactly just only even also too very quite rather pretty fairly enough
almost about above across act action activity actually add advice
advise affair affect afford afraid after afternoon again agent agree
ahead aid aim air alike alive allow almost alone along aloud already
also although always among amount analysis ancient anger angle angry
animal announce annual another answer anxiety anxious any apart apology
appeal appear apple apply appoint approach appropriate approve april
architect area argue arise arm army around arrange arrest arrive arrow
art article artificial artist artistic aside ask asleep aspect assess
asset assign assist assume assure athlete atmosphere attach attack
attempt attend attention attitude attract audience author automatic
available average avoid awake award aware awful awkward background
backward bacteria balance ball band bank bar bare bargain barn barrier
base basic basket bath battle bay beach beam bear beat beauty become
bed bee beef before begin behave behavior behind belief bell belong
below belt bench benefit beside best bet better beyond bicycle bid bill
bind bird birth bit bite bitter blame blank blast bleed bless blind
block blood blow blue board boat body boil bold bolt bomb bond bone
book boot border borrow boss bother bottle bottom bounce box boy brain
branch brave bread break breast breath breeze brick bridge brief
bright bring broad broken brother brow brown brush bubble budget build
bullet bunch burden burn burst bury bus bush business busy butter
button buy buyer cable cage cake calculate calendar calm camera camp
campaign campus cancel cancer candidate candle canvas cap capital
captain capture car card care career careful carpet carry cart case
cash cast cat catalog catch cattle cause cease ceiling celebrate cell
cement center central century ceremony certain chain chair chalk
chamber chance change channel chaos chapter character charge charity
chart chase cheap check cheese chemical chest chicken chief child
chip chocolate choice choose church circle cite citizen city civil
claim class classic classroom clause clean clear clerk clever click
cliff climb clock close cloth cloud club clue coach coast code coffee
coin cold collect college colony color column combat come comedy
comfort command comment commercial commit common company compare
compete complain complete compose compound concern concert conclude
concrete condition conduct conference confidence confirm conflict
congress connect consent consider consist constant construct consult
contact contain contemporary content contest context continue contract
contrast control convenient cook cool cope copy core corn correct cost
cottage cotton couch could count county couple course cousin cover
crack crash crawl crazy cream create credit creek crew crime crisis
critic crop cross crowd crucial cruel cruise crush cry cultural
culture cup cure curious current curtain curve customary custom cute
cycle dad daily damage dance danger dare dark database date daughter
dawn day dead deal debate debt decade decide decision deck declare
decrease deep deer defeat defend define definitely delay deliver demand
democracy demonstrate dense deny department depend deposit depression
depth deputy derive describe desert design desire desk despite detail
detect determine develop device devote diagram dialogue diamond diary
die diet differ difficult dig digital dimension dining dinner direct
dirt dirty disability disagree disappear disaster discipline discount
discover discuss disease dish dismiss display distance distinct
distribute divide divorce doctor document dog doll domain door double
doubt down dozen draft drag drama drawer dream dress drift drink drive
driver drop drum dry duck due dull dust duty each eager ear early earn
earth ease easily east easy eat echo economic economy edge editor
educate effort egg either elbow elder elect elegant element elite
elsewhere email embrace emerge emotion employ empty enable encounter
end enemy energy enforce engage engine enjoy enormous ensure enter
entire entry envelope episode equal equipment era error escape especially
essay essential establish estate estimate ethics even evening event every
evidence evil exact examine example exceed excellent except exchange
excuse execute exercise exhibit expand expect expense experience
experiment expert explain explosion expose express extend extra eye
fabric face fact factor fail faint faith fall false fame familiar
family famous fancy farm fashion fat fate father fault favorite fear
feather feature february fee feed feel fellow fence festival fetch
fever few fiber fiction field fierce fifth fight figure file fill film
final finance find fine finger finish fire firm first fish fishing fit
fix flag flame flash flat flavor flee flesh flight float flood floor
flow flour fluid fly focus fog foil fold folk follow fond food fool
foot for force forest forget form formal former fort forward found
frame free freeze frequent fresh friend frog from front frost fruit
fuel full fun function fund funeral funny fur furniture further future
gain galaxy gallery game gap garage garden garlic garment gas gate
gather gear gender gene general gentle genuine gesture ghost giant gift
gill girl give glad glance glare glass glide glimpse globe gloom
glory glove glow gluten goal goat gold golf good govern grab grace
grade grain grand grant grape graph grasp grass grave gray great green
greet grief grin grip grocery ground group grow growth guarantee guard
guess guest guide guilty guitar gun guy habit habitat hair half hall
halt hand handle hang happen happy harbor hard harm harsh harvest hat
have hazard head health hear heart heat heavy heel height helicopter
hell hello helmet help helpful hence herb here hero hers herself hesitate
hidden high highlight hill hint hip hire history hit hobby hold hole
holy home honest honey honor hook hope horizon horn horrible horse
hospital host hotel hour house hover however huge human humor hunt
hurry hurt husband hypothesis ice icon idea identify idle ignore ill
image imagine immediate immigrant immune impact implement imply import
impose improve incentive inch incident include income increase index
indicate individual industry infant influence inform ingredient initial
injure inner innocent input inquiry insect inside insist inspire install
instance instrument insult intact intake intend intense interest internal
interpret interrupt interval interview into introduce invent invest
investigate invite involve iron island issue item jacket jaguar january
jar jazz jeans jet jewel job join joke journal journey joy judge juice
jump june junior just keep kernel key kick kid kill kind kingdom kiss
kitchen knee knife knock know lab label labor lack ladder lady lake lamp
land landscape lane language lap large laser last late laugh laundry
law lawsuit layer lazy lead leaf league lean learn leather leave lecture
left leg legal legend legislation leisure lend length lens less lesson
let letter level liability liberal liberty library license lid lie life
lift light like likely limit line link lion lip liquid list listen
literally literature little live load loan lob local locate lock log
lonely long look loose lose loss lot loud love lower loyal luck luggage
lumber lunch lung luxury lyric machine mad magazine magic mail main
maintain major make male mall manage manner manufacturer many map march
margin marine mark market marriage married mask mass master match mate
material math matter may maybe mayor meal mean measure meat mechanism
media medicine medium meet member memory mental mention menu mere merit
mess metal meter method middle might mild milk mill mind mine minimum
minor minute miracle mirror miss missile mission mistake mix mode model
modest mold moment money monitor month mood moon moral more moreover
morning mosquito mostly mother motion motor mount mouse mouth move
movement movie much mud multiple muscle museum music must mutual myself
mystery myth naked name narrow nasty nation native natural near neat
necessary neck need negative neglect negotiate neighbor neither nerve
nest net network never nevertheless new next nice night noble noise
nominate none noodle noon nor normal north nose notable note nothing
notice notion novel now nuclear number nurse nut oak object oblige
observe obtain occasion occupy occur ocean odd off offer officer
official often oh oil okay old olympic omit once one onion online only
onto open operate opinion opponent opportunity option orange orbit
order ordinary organ organic origin other ought ounce our ourselves
out outcome outer outfit outline output outside oven over overall
overcome owe own owner pace pack package page pain paint pair palace
pale palm pamphlet pan panel panic pant paper parade parent park part
participant particular partly partner party pass passage passenger
passion past patch path patient pattern pause pay peace peak peanut
pear peer pen penalty pension people pepper perceive percent perfect
perhaps period permanent permit person perspective persuade pest pet
phase phenomenon philosophy photo phrase physical piano pick picnic
picture pie piece pile pilot pine pink pioneer pipe pitch pity place
plain plan plane planet plant plastic plate play pleasant please
pleasure plenty plot plus pocket poem poet poetry point pole police
policy polish polite poll pond pool poor pop popular porch pore pork
port pose position positive possess possible post pot potato potential
pound pour poverty powder power practical praise pray precise predict
prefer pregnancy premise premium prepare presence present preserve
president press pressure pretend pretty prevent previous price pride
priest primary prime principal print prior prison prisoner privacy
private prize probably problem procedure proceed process produce
product profession professor profile profit program project promise
promote prompt proof proper property proposal proposed prospect protect
proud prove provide psychology public publish pull pulp pulse pump
pupil purchase pure purpose purse pursue push put puzzle qualify
quality quantity quarter queen question quick quiet quit quite quota
quote race racial radio rage raid rail rain raise rally rampage random
range rank rapid rate rather rating ratio raw reach react read ready
real realm rear reason rebel recall receive recent recipe recognition
recommend record recover recycle reduct reduce refer reflect reform
refrigerate refuse regard region register regret regular regulate
reinforce reject relate relax release relevant relief religion rely
remain remark remember remind remote remove render renew rent repair
repeat replace reply report represent reproduce request require rescue
research resemble reservation resident resist resolution resolve resort
respect respond response rest restaurant restore restrict result resume
retain retire return reveal revenue review reward rice rich rid ride
rifle right rigid rim ring riot ripe rise risk rival river road roar
roast robot robust rock rocket rod role roll roof rookie room root rope
rose rough round route routine row royal rub rude rug rule run rural
rush russian sack sad safe sail saint salad salary sale salon salt
salute same sample sanction sand sarah sat satellite satisfaction sauce
save say scale scan scandal scared scene schedule scheme scholar
school science scissors scope score scout scrap screen screw script
scrub sculpture sea search season seat second secret secretary section
sector secure seed seek seem segment seize select sell semen semester
senate send senior sense sentence separate sequence series serious
serve service session set settle seven severe sew sex shade shaft
shake shallow shame shape share shark sharp she sheep sheet shelf shell
shelter shift shine ship shirt shock shoe shoot shop short shot should
shoulder shout show shower shred shrink shut shy sick side sigh sight
sign signal significance silent silk silly silver similar simple
simply sin since sing single sink sir sister sit site situation six
size ski skill skin skirt skull slave sleep slice slide slight slim
slip slope slot slow small smart smell smile smoke smooth snack snake
snap snow so soak soccer social society sock soda sofa soft software
soil solar soldier solid solution solve some son song soon sophisticated
sorry sort soul sound soup source south space spare spatial speak
special species specific speech speed spell spend sphere spill spin
spirit split sponsor spoon sport spot spread spring square squeeze
stability stable stadium staff stage stair stake stand star stare
start state status stay steady steal steam steel steep steer stem step
stereo stick still stir stock stomach stone stop store storm story stove
straight strange strategic stream street stress stretch strict strike
string strip stroke stroll strong structure struggle student studio
study stuff stupid style subject submit substance succeed such sudden
suffer suggest suite summer summit super supply support suppose supreme
sure surface surgery surprise surround survey survive suspect sustain
swallow swamp swap swear sweat sweep sweet swell swim swing switch
sword syllable symbol symptom system table tackle tail take tale talent
talk tall tank tap tape target task taste tattoo taxi teach team tear
technical technique technology teen telephone telescope television tell
temperature temple temporary ten tend tendency tennis tension tent
term terrible territory test than thank that thaw theater their theme
theory therapy there therefore they thick thief thin thing think third
thirsty this thorough thread threat three throat through throw thumb
ticket tide tie tight tile till timber time tin tiny tip tire title to
tobacco today toe together toilet token tomato tomorrow tone tongue
tonight too tool tooth top topic toss total touch tough tour toward
toward towel tower toxic toy trace track trade tragedy train transfer
transform translate transmit transport trap travel tray tread treat
treaty tree trend trial tribe trick trigger trim trio trip troop trouble
truce truck true truly trunk trust truth try tube tuition tumble tuna
tune tunnel turkey turn tutor twenty twin twist two type typical ugly
ultimate umbrella unable unaware uncle under undo unfair unfold
unfortunate uniform union unique unit universal universe university
unknow unknown unlike unlikely until unusual up upon urban urge us use
used useful usual utility vacation vacuum valid valley van various vary
vast vegetable vehicle vendor venture venue verb verdict version very
vessel vest veteran via victim victory video view village violate
violence violin virtual virus visible vision visit visual vital vivid
vocab vocal voice volume volunteer vote vulnerable wage waist wait wake
walk wall wander want war warm warn wash waste watch water wave way
weak wealth weapon wear weather weave wedding weed week weigh weird
welcome welfare well west wet whale what wheat wheel when whenever
where whereas whether which while whip whisper white who whole whose
why wide widow wife wild will wind window wine wing winner winter wipe
wire wisdom wise wish witness wolf woman wonder wood wool word work
worker workshop world worry worship worst worth would wound wrap wrist
write wrong yard yeah year yell yellow yes yesterday yet yield you young
youth zone zoo
"""

PROSE_LEXICON: frozenset[str] = frozenset(_LEXICON_WORDS.split())

# Derivation allowance suffixes (spec §2.1).
_DERIVATION_SUFFIXES = ("-s", "-es", "-ed", "-ing", "-ly", "-er", "-est")
_DERIVATION_SUFFIXES = tuple(s[1:] for s in _DERIVATION_SUFFIXES)

# Soft forbidden constructs (spec §2.1) — literal / word-boundary list.
_FORBIDDEN = (
    "and/or", "etc.", "i.e.", "e.g.", "in order to", "please", "might",
    "could", "perhaps", "possibly", "maybe", "should",
)
_FORBIDDEN_RES = tuple(
    (phrase, re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.IGNORECASE))
    for phrase in _FORBIDDEN
)

_PASSIVE_RE = re.compile(
    r"\b(is|are|was|were|be|been|being)\s+\w+ed\b", re.IGNORECASE
)

# Non-Latin script ranges (spec §2.1). Verified against unicodedata at
# implementation time: every sample char in the tests carries the named
# script in unicodedata.name(). Deliberately NOT included: Latin
# Extended / accents, General Punctuation, arrows (2190-21FF),
# box-drawing (2500-257F), emoji — none of those trip non_english.
_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0370, 0x03FF, "Greek"),
    (0x0400, 0x04FF, "Cyrillic"),
    (0x0590, 0x05FF, "Hebrew"),
    (0x0600, 0x06FF, "Arabic"),
    (0x0750, 0x077F, "Arabic"),
    (0x08A0, 0x08FF, "Arabic"),
    (0x0900, 0x097F, "Devanagari"),
    (0x0E00, 0x0E7F, "Thai"),
    (0x1100, 0x11FF, "Hangul"),
    (0x3040, 0x309F, "Hiragana"),
    (0x30A0, 0x30FF, "Katakana"),
    (0x3400, 0x4DBF, "CJK"),
    (0x4E00, 0x9FFF, "CJK"),
    (0xAC00, 0xD7AF, "Hangul"),
    (0xF900, 0xFAFF, "CJK"),
    (0xFB50, 0xFDFF, "Arabic"),
    (0xFE70, 0xFEFF, "Arabic"),
    (0xFF00, 0xFFEF, "Fullwidth"),
    (0x20000, 0x2A6DF, "CJK"),
)


@dataclasses.dataclass(frozen=True)
class ProseViolation:
    rule: str          # "over_limit" | "non_english" | "sentence_length" | ...
    severity: str      # "hard" | "soft"
    detail: str        # one short human-readable line


@dataclasses.dataclass(frozen=True)
class ProseResult:
    char_count: int
    violations: tuple[ProseViolation, ...]

    @property
    def hard(self) -> tuple[ProseViolation, ...]:
        return tuple(v for v in self.violations if v.severity == "hard")

    @property
    def soft(self) -> tuple[ProseViolation, ...]:
        return tuple(v for v in self.violations if v.severity == "soft")

    @property
    def ok(self) -> bool:
        """No HARD violations (soft violations never block delivery)."""
        return not self.hard

    def correction_text(self) -> str:
        """The retry message. Short by construction (<1000 chars) and
        itself rule-compliant: every word is in PROSE_LEXICON or a
        derivation, no forbidden construct, no passive be+ed."""
        rules = ", ".join(v.rule for v in self.hard) or "over_limit"
        text = (
            f"[prose note] Your last reply broke these rules: {rules}. "
            f"Reply again in plain English. Keep it under "
            f"{HARD_LIMIT_CHARS} characters. Use short sentences "
            f"with common approved words only."
        )
        return text[:900]


@dataclasses.dataclass(frozen=True)
class ProseConfig:
    limit: int = HARD_LIMIT_CHARS
    sentence_max_words: int = SENTENCE_MAX_WORDS
    enabled: bool = True


def _valid_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def load_prose_config() -> ProseConfig:
    """Defaults, plus an optional <get_config_dir()>/prose.json override.

    App-owned only: the file is read exclusively from get_config_dir();
    a project-supplied prose.json is never consulted (R-69-10).
    Missing/unreadable/malformed -> defaults. Never raises.
    """
    defaults = ProseConfig()
    try:
        path = os.path.join(get_config_dir(), "prose.json")
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except Exception:
        return defaults
    if not isinstance(raw, dict):
        return defaults
    limit = defaults.limit
    for key in ("limit", "max_chars", "hard_limit_chars", "char_limit"):
        if key in raw and _valid_positive_int(raw[key]):
            limit = raw[key]
            break
    sentence_max = defaults.sentence_max_words
    for key in ("sentence_max_words", "sentence_length", "max_sentence_words"):
        if key in raw and _valid_positive_int(raw[key]):
            sentence_max = raw[key]
            break
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        enabled = True
    return ProseConfig(limit=limit, sentence_max_words=sentence_max,
                        enabled=enabled)


def _extension_words() -> frozenset[str]:
    """App-owned lexicon extension: <get_config_dir()>/prose-words.txt,
    one word per line, '#' comments. Missing/unreadable -> empty.
    Never read from the project."""
    try:
        path = os.path.join(get_config_dir(), "prose-words.txt")
        words: set[str] = set()
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                word = line.split("#", 1)[0].strip().lower()
                if word:
                    words.add(word)
        return frozenset(words)
    except Exception:
        return frozenset()


# ---------------------------------------------------------------- masking
_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_INLINE_RE = re.compile(r"`[^`\n]*`")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
# Paths: a leading ./ ../ ~/ or /, a path with a file extension, or
# 3+ segments. Deliberately NOT a bare "word/word" — "and/or" is a
# listed forbidden construct and must survive masking to be flagged.
_PATH_RE = re.compile(
    r"(?:(?<![\w/])[\w.\-]+(?:/[\w.\-]+)+\.[A-Za-z]{1,8}\b"
    r"|(?<![\w/])[\w.\-]+(?:/[\w.\-]+){2,}\b"
    r"|(?:^|\s)(?:~?\.?/)[^\s]*)"
)


def _blank(span: str) -> str:
    """Same-length placeholder: spaces, but keep newlines so offsets
    and line numbers do not shift."""
    return "".join("\n" if ch == "\n" else " " for ch in span)


def _mask(text: str) -> str:
    """Mask fenced code, inline code, URLs, and file paths with a
    same-length placeholder so they trip no rule and shift no offset.
    Applied before every rule EXCEPT over_limit (raw length)."""
    masked = _FENCE_RE.sub(lambda m: _blank(m.group(0)), text)
    masked = _INLINE_RE.sub(lambda m: _blank(m.group(0)), masked)
    masked = _URL_RE.sub(lambda m: _blank(m.group(0)), masked)
    masked = _PATH_RE.sub(lambda m: _blank(m.group(0)), masked)
    return masked


# ---------------------------------------------------------------- rules

def _script_name(codepoint: int) -> str | None:
    for lo, hi, name in _SCRIPT_RANGES:
        if lo <= codepoint <= hi:
            return name
    return None


def _check_non_english(masked: str) -> list[ProseViolation]:
    seen: dict[str, tuple[int, str]] = {}
    for idx, ch in enumerate(masked):
        script = _script_name(ord(ch))
        if script is None or script in seen:
            continue
        line = masked.count("\n", 0, idx) + 1
        seen[script] = (line, ch)
    out: list[ProseViolation] = []
    for script, (line, ch) in seen.items():
        cp = unicodedata.name(ch, "")
        out.append(ProseViolation(
            rule="non_english", severity="hard",
            detail=(
                f"{script} text at line {line} "
                f"(U+{ord(ch):04X} {cp}); reply in English only"
            ),
        ))
    return out


_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")


def _check_sentences(masked: str, max_words: int) -> list[ProseViolation]:
    out: list[ProseViolation] = []
    for frag in re.split(r"[.!?]+", masked):
        words = _WORD_RE.findall(frag)
        if len(words) > max_words:
            snippet = " ".join(words[:6])
            out.append(ProseViolation(
                rule="sentence_length", severity="soft",
                detail=(
                    f"sentence has {len(words)} words "
                    f"(limit {max_words}): {snippet} ..."
                ),
            ))
    return out


def _check_forbidden(masked: str) -> list[ProseViolation]:
    out: list[ProseViolation] = []
    for phrase, pattern in _FORBIDDEN_RES:
        if pattern.search(masked):
            out.append(ProseViolation(
                rule="forbidden_construct", severity="soft",
                detail=f"forbidden construct: {phrase!r}",
            ))
    return out


def _check_passive(masked: str) -> list[ProseViolation]:
    out: list[ProseViolation] = []
    for m in _PASSIVE_RE.finditer(masked):
        out.append(ProseViolation(
            rule="passive_voice", severity="soft",
            detail=f"possible passive voice: {m.group(0)!r}",
        ))
        if len(out) >= MAX_REPORTED_VIOLATIONS:
            break
    return out


def _is_approved(
    raw_token: str, lexicon: frozenset[str]
) -> bool:
    # raw_token is a whitespace-delimited token, punctuation stripped
    # by the caller at the ends only.
    if any(ch in raw_token for ch in "_./:"):
        return True
    if any(ch.isdigit() for ch in raw_token):
        return True
    letters = [ch for ch in raw_token if ch.isalpha()]
    if len(letters) <= 1:
        return True
    if len(letters) <= 6 and all(ch.isupper() for ch in letters):
        return True  # acronym, ALL-CAPS <= 6
    word = raw_token.lower().strip("'\"")
    if word.endswith("'s"):
        word = word[:-2]
    word = word.replace("-", "")
    if not word:
        return True
    if word in lexicon:
        return True
    # Iterated stripping: walkers -> walk+er -> walk; approvals ->
    # approval+s -> approve+al is NOT a spec suffix, so approval is
    # also carried in the lexicon itself.
    candidates = {word}
    for _ in range(3):
        added = set()
        for cand in candidates:
            for suffix in _DERIVATION_SUFFIXES:
                if cand.endswith(suffix) and len(cand) > len(suffix) + 1:
                    stem = cand[: -len(suffix)]
                    added.add(stem)
                    added.add(stem + "e")
                    if len(stem) >= 2 and stem[-1] == stem[-2]:
                        added.add(stem[:-1])  # stopped -> stopp -> stop
        if not added - candidates:
            break
        candidates |= added
        if candidates & lexicon:
            return True
    return bool(candidates & lexicon)


def _check_unapproved(
    masked: str, lexicon: frozenset[str]
) -> list[ProseViolation]:
    unknown: list[str] = []
    seen: set[str] = set()
    for raw in masked.split():
        token = raw.strip("()[]{}<>\"'*#,;!?")
        # Strip a trailing sentence terminator left attached by split;
        # internal '.'/'/' stay (always-allow) via _is_approved.
        token = token.rstrip(".!?")
        if not token:
            continue
        if _is_approved(token, lexicon):
            continue
        key = token.lower()
        if key not in seen:
            seen.add(key)
            unknown.append(key)
    if not unknown:
        return []
    shown = unknown[:MAX_REPORTED_VIOLATIONS]
    detail = (
        f"{len(unknown)} unapproved word(s): {', '.join(shown)}"
    )
    if len(unknown) > MAX_REPORTED_VIOLATIONS:
        detail += f" (+{len(unknown) - MAX_REPORTED_VIOLATIONS} more)"
    return [ProseViolation(
        rule="unapproved_word", severity="soft", detail=detail,
    )]


def check_prose(
    text: str, config: ProseConfig | None = None
) -> ProseResult:
    """Run all prose rules over *text* (pure, deterministic).

    over_limit uses the RAW length (fenced code included); every other
    rule runs over the masked text."""
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise ValueError(
            f"check_prose expects str, got {type(text).__name__}"
        )
    if config is None:
        config = load_prose_config()
    char_count = len(text)
    if not config.enabled:
        return ProseResult(char_count=char_count, violations=())

    violations: list[ProseViolation] = []
    if char_count > config.limit:
        violations.append(ProseViolation(
            rule="over_limit", severity="hard",
            detail=(
                f"{char_count} characters exceeds limit {config.limit}"
            ),
        ))
    masked = _mask(text)
    violations.extend(_check_non_english(masked))
    violations.extend(_check_sentences(masked, config.sentence_max_words))
    violations.extend(_check_forbidden(masked))
    violations.extend(_check_passive(masked))
    lexicon = PROSE_LEXICON | _extension_words()
    violations.extend(_check_unapproved(masked, lexicon))
    return ProseResult(char_count=char_count, violations=tuple(violations))


def prose_gate_decision(
    result: ProseResult,
    retries_used: int,
    config: ProseConfig | None = None,
) -> str:
    """Return "pass" | "retry" | "flag".

    - no hard violations                    -> "pass"
    - hard violations and retries_used == 0 -> "retry"
    - hard violations and retries_used >= 1 -> "flag"
    Soft violations never change the decision. A disabled config
    always passes."""
    if config is not None and not config.enabled:
        return "pass"
    if not result.hard:
        return "pass"
    if retries_used == 0:
        return "retry"
    return "flag"
