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
SENTENCE_MAX_WORDS = 35
MAX_REPORTED_VIOLATIONS = 12

# ---------------------------------------------------------------- lexicon
# Own-authored, generous common-English set (4759 words) — starter set
# extended by SPEC-69 lexicon tuning against the real transcript corpus.
# NOT the ASD-STE100 list (copyrighted; not shipped).
_LEXICON_WORDS = """
a ability able abolish abort aborts about above
absence absent absolute absorb abstract absurd abuse academia
academic accents accept acceptable acceptance accepted accepting accepts
access accident accidentally accommodate accompanist accomplish according account
accrue accumulate accumulated accuracy accurate accuse achieve ack
acknowledged acknowledges across acs act action actionable activation
active activity actor actress actual actually acute ad
adapt adaptor add added addition additions address addressed
addresses adds adequate adhere adjacent adjudicate adjudicated adjudication
admire admission admit admits admitted adopt adopted adoption
advance advantage adventure adversarial adversarially advertise advice
advise advisory aerospace affair affect affirm afford afraid
after afternoon again against agency agent ago agree
ahead aid aim air aircraft airlines alarm album
alcohol alert algorithm alias aliases aliasing alignment alike
alive all allow allowed allowlist allowlisted allows ally
almost aloe alone along alongside aloud alphacoder already
also alter alternative alternatively although always am ambassador
amber ambiguities ambiguous amend amended amendment amendments amends
america american among amount amplifier amuse an analysis
analyzer ancestor ancestors anchor anchors ancient and anger
angle angry animal animate animation annotate annotation announce
annual another answer anthropic anxiety anxious any anything
anytime anyway anywhere apart apologize apology app apparent
appeal appear appeared appears append appended appending appends
apple applicable application applied applies apply appoint appreciate
approach appropriate approval approve approved approves approximate april
arbitrary archaeology architect architecture archive are area arg
args arguably argue argument arguments argv arise arisen
arithmetic arity arm army arose around arrange arrest
arrival arrive arrow art artefacts article articulation artificial
artist artistic as aside ask asked asks asleep
aspect aspen assay assembly assert asserted asserting assertion
assertions asserts assess asset assets assign assigned assignments
assist assistant associate assume assumption assumptions assure at
athlete atmosphere atomic attach attachment attack attain attempt
attend attention attic attitude attract attribute audience audio
audit audited auditor audits author authority auto automatic
autumn auxilium available avenue average avoid await awaiting
awake award aware awareness away awful awkward babble
bachelor back backdrop backed backfill background backlog backticked
backticks backup backward bacteria bacterial bad badge bake
baked balance ball ban band bandage bank bankrupt
banned banner banning bar bare barely bargain barge
barn barrier base baseline basic basket batch batched
batches bath battery battle bay be beach beacon
beam beamform bear beard bearing beast beat beauty
became because become becomes bed bee beef been
beetle before beg began begin begins behalf behave
behavior behavioral behaviorally behaviour behaviours behind beige being
belief bell belong below belt bench bend beneath
benefit bent berlin beside bespoke best bet betray
better between bewilder beyond bias bible bicycle bid
bien big biggest bike bill billion binary bind
biology bird birth biscuit bit bite bitter black
blade blame blank blanket blast blaze bleed blend
bless blind block blocked blocking blood blow blue
blur board boat bodies body boil bold bolt
bomb bond bone bonus book bookkeeping boost boot
boots border born borrow boss both bother bottle
bottom bounce bound boundaries boundary bounded bounds box
boy brace brackets brain brake branch brand brass
brave breach bread breadth break breast breath breathe
breed breeze brethren bribe brick bridge brief bright
bring brings brisk broad broke broken brook brother
brought brow brown browse bruise brush bubble bucket
budge budget buffer buffering bug bugs build builds
built bulb bullet bump bunch bundle burden burn
burst bury bus bush busiest business bust busy
but butter button buy buyer by bypass bypassed
bypasses bytes cabbage cabin cable cache cached cactus
cage cake calculate calendar call callback callbacks called
calls calm came camelcase camera camp campaign campus
can canal cancel cancellable cancer candidate candle cannot
canonical canton canvas cap capable capacity capital captain
capture car card care career careful carefully cargo
carpet carried carrier carries carry cart cascade case
cash casino cast castle casual cat catalog catch
cathedral cattle caught cause cave caveat cease ceiling
celebrate cell cellar cement center central century cereal
ceremony certain cfg chain chair chalk challenge chamber
champion chance change changed changes channel chaos chapter
char character characterisation characters charge charity charm chars
chart chase chat chatham cheap check checklist checkout
checkpoint cheek cheer cheese chemical chest chicken chief
child children chill chin chinese chip chocolate choice
choose chose chronic chunk church cigarette cinema circle
circular circumstance citation cite citizen citizens city civil
clad claim clamp clang clap clarified clarify class
classic classification classified classifies classify classroom claude clause
clay clean cleaner cleanup clear clearing clerk clever
click client cliff climb clinic clip clipped clips
clobbered clock clone cloned close closed closes closure
cloth cloud club clue clump cluster clustered clusters
cmake coach coal coast coat code codepoint coffee
coherent coin coinage coincide cold collaborate collapse collateral
collect collection college collide collision colon colony color
colour column combat combined come comedy comes comfort
comfortably comic coming command commemorate commence comment commentary
commercial commission commit committed common commune communism community
compacted companion company compare comparison comparisons compatible compete
compile compiled compiles compiling complain complement complete completed
completely completeness completion complex component compose composition compound
comprehensive compression comprise computation compute computer concede conceded
conceive concentrate concept concern concerning concert conclude concluded
concrete concurrency condition conditional conduct cone confer conference
confide confidence config configuration configure configured confined confirm
confirmable confirmation conflict conformance conftest confuse confused congress
connect connection consecutive consensus consent conservative consider considered
considers consist consistency consistent consistently consisting consolidate consolidated
constant constitutive constraints construct construction consult consultation consumed
consumer contact contain containment contemporary content contention contest
context continent continuation continue continued continues contract contradiction
contradictory contradicts contrary contrast contribute control convenience convenient
convention conventions conversation converse conversion convert converted converter
convinced cook cooking cool cooler cooperate cope copied
copies copy copyrighted cord core corn correct correction
corrections correctness correspond corrupt corrupted corruptions cosmetic cosmetics
cost cottage cotton couch cough could council count
counter country county couple courage course cousin cover
coverage crack craft crash crater crawl crazy cream
create created creates creation creative credential credit creek
creep crest crew cricket crime crisis criteria criterion
critic critical criticals critics critique crop cross crowd
crown crucial cruel cruise crush crutch cry crystal
ctx cubic cuddle cue culprit cultivate cultural culture
cup cupboard cure curiosity curious current curtain curve
cushion custody custom customary cut cute cuts cwd
cycle dad daemon daily damage damp dance danger
dangling dare dark darling data database date daughter
dawn day days dead deal dealer death debate
debris debt debug debugger dec decade decay december datetime
decide decision decisive deck decl declare decline decorate
decrease dedicated dedupe deemed deep deer default defaults
defeat defect defective defects defence defend defensive defer
deferral define defined defines definite definitely definition definitive
degrade delay delegate delegated delegating delegation delete deleted
deletes deleting deletion deletions deliberate deliberately delicate delighted
deliver delivery delta deltas demand democracy democratic demonstrate
demonstration denied dense dental deny dep depart department
depend dependabot dependencies dependency depends deploy deposit depress
depression depth deputy derivation derive describe description descriptions
descriptive desert deserve deserves design desire desk despair
desperate despise despite destination destroy detach detached detail
detect detection determine dev develcakes develop deviate deviation
deviations device devise devote diagnose diagnosis diagnostic diagnostics
diagram dialogue diamond diary dict dictionary did die
died dies diet diff differ difference different difficult
difficulty diffs dig digest digital dignify dilemma dim
dimension dining dinner dinosaur dir direct direction directions
directive directory dirs dirt dirties dirty disability disable
disabled disagree disappear disarm disaster discard discarded discards
discipline disclose disclosed disclosure disconnect discount discover discovery
discrepancies discrepancy discriminates discriminating discriminator discuss discussion disease
disgust dish disjunct disk dismiss disorder dispatch dispatched
dispatches dispatching display dispose disposition dispute disregard dissatisfied
dissolve distance distinct distinguishes distract distribute ditch dive
diverse divide divine divorce do doc docs docstring
doctor document documentation dodge does dog doll dollar
domain dominant dominion donate done door dose dot
double doubt dove down download dozen draft drag
drain drama draw drawer dread dream dress dribble
drift drill drink drip drive driver drop dropdown
drown drum dry dual duck due dull dump
dune duplicate duplicated duplicates duplication duration during dust
duty dwarf dwell dynamic dynamically each eager eagle
ear earlier early earn earth ease easiest easily
east eastern easy eat echo economic economy ectopic
edge edit edited editing edition editor edits educate
education eerie efface effect effective efficiency effort egg
egress eight either elbow elder elect electric elegant
element elite ellipsis eloquent else elsewhere email embark
embarrass embedded embrace emerge emergency emit emits emitted
emoji emotion empirically employ empty enable enablement enact
enclose encounter encourage end endless endpoint endstream enemy
energy enforce enforcement engage engagement engine english enhance
enjoy enlarge enlighten enlist enormous enough enrich enrol
enroll ensure enter enterprise entertain enthusiasm entire entrance
entries entry enumerable enumerate enumerates enumeration env envelope
environment episode equal equipment equivalent era erase err
errno error escalate escape especially essay essential establish
estate estimate etc etch ethic ethics eval evaluate
evaluated evasion even evening event ever every everything
evidence evil evoke exact exactly examine example exceed
excel excellent except exception exchange excite excluded excludes
excluding exclusion excuse exec execute execution exempt exercise
exert exhaust exhaustion exhaustive exhibit exile exist existed
existence existing exists exit exits expand expect expectations
expected expects expedition expel expense experience experiment expert
expire expired expiry explain explicit explicitly explode exploration
explosion export exported expose exposure express extend extension
extensions extensive extensively extent external extra extract extracted
extraction extreme eye fabric facade face facility fact
factor factually faculty fade fail failed failover failure
failures faint fair fairly faith faithful fake fakes
fall fallback fallbacks falls false fame familiar familiarity
families family famine famous fancy fantastic fantasy far
fare farm fascinate fashion fast fasten fat fatal
fate father fathom fatigue fault favorite favour favourable
fd fear feat feather feature february fed federal
fee feed feedback feel feels fell fellow felt
female feminine fence fern ferry festival fetch fever
few fiber fibre fiction field fierce fifteen fifth
fifty fight figure file filename filenames files fill
film filter final finally finance find finds fine
finger finish fire firm first fish fishing fit
five fix fixture fixtures flag flame flank flare
flash flat flavor flavour flee fleece flesh flexible
flight fling flip flips float flood floor flop
flour flow fluent fluid flush fly foal foam
focus fog foil fold folk follow followed following
follows followup fond food fool foot for forbid
forbidden force forced forecast foreign forest forge forget
forgive fork form formal format formatting former forsake
fort forth fortune forty forum forward fossil foster
foul found four fraction fragile fragment frame framework
free freeze frequent fresh fri friction friend friends frighten
frog from front frost fruit fuel fulfill full
fully fumble fun func function fund funeral funny
fur furious furnish furniture further furthermore future fuzz
gadget gain galaxy gallery gallop gamble game gap
garage garbage garden garlic garment gas gasp gate
gateway gather gave gaze gear gem gen gender
gene general generally generate generated generation generic generous
genius genre gentle genuine gesture get getaddrinfo gets
georgian ghost giant gift giggle gill gimlet girl git
github give given gives glad glance glare glass
gleam glean glib glide glimpse glob global globe
gloom glory glove glow glue gluten go goal
goat goblin god goes gofmt gold golf gone
good gorgeous goroutine got govern grab grace grade
grain grammar grammars grand grant grape graph grasp
grass grateful grave gray grease great green greet
grep greps grew grief grill grim grin grind
grip grit grocery ground group grow grows growth
grubby grudge guarantee guard guess guest guide guilt
guilty guise guitar gulp gum gun gust gut
guy habit habitat habitually had hail hair half
hall hallway halt halves hammer hand handicap handle
handoff handy hang happen happened happens happy harbor
harbour hard hardcoded hardcodes hardened hardening hardlink hardly
harm harmless harsh harvest has hash hashed haste
hasty hat hatch hate haul have having hazard
haze he head headless headline headroom heal health
healthy heap hear heard hearing hears heart heat
heave heavy hectic hedge hedges heel height heir
helicopter helix hell hello helmet help helped helpful
helps hemisphere hence her herald herb herd here
hero hers herself hesitate hesitation hi hidden hide
hiding high highlight highway hijack hijacking hill hilly
him hinge hint hip hire his hiss historical
history hit hitch hive hoard hoarse hobby hog
hold hole holiday hollow holy home hone honest
honesty honey honor honour hook hoop hope horizon
horn horrible horror horse horses hose hospital host
hostile hot hotel hour house household hover how
however huddle huge hum human humane humor humour
hunk hunks hunt hurry hurt husband hush hut
hutch hygiene hymn hymnal hypocrisy hypocritical hypothesis hypothetical
hysterical i ice icon id idea idempotency identical
identically identifier identifiers identify identity idiom idle idol
ids if ignore ill illness illustrate image imagine
imitate immediate immense immigrant immune impact impart impeach
implement implementable implementation imply import important impose impress
improve impulse in inactive inbound incentive inch incident
incl include included includes income incomplete increase incremental
incrementally independent independently index indian indicate indifferent indignant
indignation individual induce indulge industry inert infant infect
infection inflate influence inform informational ingredient inhabit inhabits
inherit inherits ini initial initialise initiate inject injected
injection injure injury inline inner innocent inode input
inquire inquiry insect insert inserted insertions inside insight
insist inspect inspire install instance instant instead instruct
instruction instructions instrument insult insurance insure int intact
intake integrate integrity intend intended intense intent interact
interaction interactive intercept interest interfere interior intermediate internal
international interpret interrupt intersect interval interview intimate intimidate
into intrigue introduce intrude invalid invalidated invariant invent
invert inverted invest investigate investigation invisible invite invocation
invoke invoked involve iron irrelevant is island isolate
isolation issue it itch item iterated iteration iterations
its itself ivory jab jack jacket jaguar jam
jan january japanese jar jazz jeans jelly jerk
jest jet jewel jilt jingle job jog join
joint joke jolly jolt journal journey joy judge
judgment judicial juggle juice jumble jump june jungle
junior jury just justice justifiable justification justify keel
keen keep keeps kept kernel key keyless keyword
khaki kick kid kill killed kills kind kingdom
kiss kit kitchen kitten knee kneel knew knife
knock knot know knowledge known knows lab label
labor labour lack ladder laden lady lag lake
lament lamp land landscape lane language lap large
largely lark laser lash last latch late latency
later latin laugh launch launder laundry lava lavish
law lawn lawsuit layer lazy lead leader leads
leaf league leak leaks lean leap learn learned
learns lease least leather leave leaves lecture led
left leftover leg legacy legal legend legislation legitimate
leisure lemon lend length lens less lesson let
lets letter level lever lexical lexicon liability liable
liberal liberty library license lick lid lie lieutenant
life lifecycle lift light like likely likewise limb
limit limitation limp line linger link lint linter
lion lip liquid list listen listevents listmail literacy
literal literally literals literature litre little live lived
liveguard lively lives lizard llm load loaf loan
lob lobby loc local locate location locations lock
lodge log logic logtool lonely long look looked
looks loop looped loose loot lord lose loses
loss lost lot loud lounge love loved lovely
lover loves low lower lows loyal lucid luck
luggage lumber luminous lump lunar lunch lung lurch
lure lurk lush lust luxury lying lyric macaroni
machine machinery macro mad made magazine magic magnet
magnificent maid mail mailaccount mailbox mailfmt main mainly
maintain mainwindow major majority make makes male malformed
mall man manage mandate mandated mandates mandatory manifest
manner manor mansion manual manually manufacture manufacturer many
map mar marble march margin marine mark markdown
market markspeaking marriage married marry marshal marshals marvel
mask mass master match mate material materialization materialized
math matrices matrix matter mature maul max maximum
maxtokens may maybe mayonnaise mayor me meadow meager
meagre meal mean meaningful means meant measure meat
mechanical mechanically mechanism medal media mediate medicine mediocre
medium meet meets melody melt member membership memory
men menace mend mental mention menu mere merely
merge mergeable merged merit merry mesh mess message
met metadata metal metamorphosis meter method meticulous metre
metric mexican mic micah mice michelin mickey middle
midnight might migrated migration mild mile milk mill
miller millimetre mind mine mingle minimal minimax minimum
minister minor mint minted minute miracle mirror misbehaves
misclassified mismatch misreads miss missile mission mistake misunderstand
mitigate mix mixin moan mob mock mocked mode
model modest modified modify module modules moist molasses
mold mollify moment mon monday money monitor monkey
monkeypatch monotony monster month mood moon mop moral
more moreover morning mosquito moss most mostly mother
motion motor mount mountain mourn mouse mouth move
moved movement moves movie ms msgs mtime much
mud muddle muffle mug mule multiple multiply murder
murmur muscle museum mushroom music musical must mutant
mutants mutate mutated mutation mutations mute mutter mutual
my myself mystery myth nab nag nail naked
name napkin narc narcotic narrate narration narrow nasty
nation native natural nature ne near nearly neat
necessary neck need needed needle needs negative neglect
negotiate neighbor neighbour neither nerve nest net network
never nevertheless new newline news next nextlocalmidnight nice
niche nick night nil nine no noble nobody
nod node nodes noise noiseless nominate none noodle
noon nor normal normalisation normalise normalises normalization normalize
normalized normally north northeast northern nose not notable
notary note nothing notice notion novel novelty now
nowhere npx nuance nuclear nude nudge nudging nuisance
numb number numeric numerous nurse nursery nut oak
oar oasis obey object oblige obscure observe obstacle
obtain obvious occasion occupy occur occurrence occurrences ocean
odd ode odour of off offer offered offers
office officer official offset offsets often oh oil
ok okay old olympic omission omit on onbatch
once one onion online only onto open openai
openclaw opendot opened opens operate opinion opponent opportunity
oppose oppress option optional or oracle orange orbit
orchestrate order ordinary organ organic organise organize origin
original orphan other others otherwise ought ounce our
ours ourselves out outcome outer outfit outline output
outright outside outwit oven over overall overcome overflow
overlap overlay override overwrite owe owl own owner
ownership pace pack package pact pad paddle page
paid pain paint pair palace pale palm pamphlet
pan panel panic pant paper parade parallel param
parameter parametrized params parcel pardon pare parent parish
parity park parliament parole parrot parse parser parses
part partial partially participant participle particle particular partly
partner party pass passage passenger passion passive passphrase
passthrough password past paste patch patent path patience
patient pattern pause pave pay payload pays peace
peak peanut pear pearl peasant pebble peek peel
peer peg pen penalty pence pending pendulum penicillin
pension people pepper per perceive percent perch perfect
perform perfume perhaps peril period perish permanent permit
perpetual persist persisted persistence persists person perspective persuade
pesky pest pet phantom pharmacy phase phenomenon philosophy
phone photo photograph phrase physical piano pick pickle
picnic picture pie piece pierce pig pigeon pile
pill pilot pin pinch pine pink pinned pinning
pioneer pip pipe pirate pistol pitch pity pivot
pkg place placeholder placement plain plaintext plan plane
planet plank plant plaster plastic plate platform plausible
play playback played plays pleasant please pleasure pledge
plentiful plenty plod plop plot plow ploy pluck
plug plugin plum plumbing plunge plus pocket poem
poet poetry point poise poison poisons pole police
policy polish polite political poll pollution pond ponder
pool poor pop popcorn pope popover popular populated
populates population porch pore pork port portion pose
position positional positionals positive possess possession possibility possible
possibly post postpone posture pot potato potential pouch
pound pour poverty powder power practical practice praise
prank prattle prawn pray preach preamble precede precedent
precedes precious precise precondition predates predict prefer prefetch
prefix prefkey pregnancy pregnant preimage prejudice preload premise
premium preoccupy prep preparation prepare prerequisite prerequisites prescribe
presence present preserve preset presets president press pressure
presume pretend pretty prevail prevent preview previous price
pride priest primarily primary prime prince princess principal
print prior priority prison prisoner pristine privacy private
prize probable probably probe probed probes problem procedure
proceed process produce product production profession professor profile
profit profound program programmatic programmatically programme progress prohibit
project prolong promise promote prompt pronoun proof proper
property proposal propose proposed prose prospect prosper prosperity
prosperous protect protection protest protocol proud prove proven
provenance provide provided provides proviso provoke prs prudent
prune pry psychic psychology public publicity publish puff
pull pulp pulse pump pumpkin punch punctual puncture
punish pupil purchase pure purge purity purpose purse
pursue push put puts puzzle pyproject pyramid pytest
python qmail qrusher qsmtco quail quaint quake qualify
quality quantity quarter quash quaver queen queer quench
query quest question queue queued quick quickly quiet
quill quilt quit quite quota quote rabbi rabbit
race racial rack racy radar radiant radio rage
raid rail rain raise rake rally ramp rampage
ran ranch rand random range rangeortoday rank rant
rap rape rapid rare rash rate rather ratify
rating ratio rationale rattle ravage raven raw ray
razor reach reachability reachable reached reaches react read
readable readback readily reads ready real realistic really
realm realpath reap rear reason reasoningeffort rebel rebuilt
recall receive receivedat recent recess recipe recite reckless
reckon reclaim recognition recognize recommend recommendation reconcile reconciled
record recount recover recovery recruit recycle red
redesign redirect redoing reduce refer reference references referencing
refined reflect reform refrain refresh refreshes refrigerate refs
refuge refusal refusals refuse refuted refuting regard regarding
regardless regenerate regenerated regenerating regeneration regens regex regime
region register registration registry regression regressions regret regular
regulate reinforce reinterpret reinterpreted reinterprets reissuing reject rejoice
relate relation relative relax relay release relevant relief
religion relocated relpath rely remain remainder remained remains
remark remedy remember remembered remembers remind remorse remote
removable removal remove rename renamed render renegade renew
rent renumbered reorder repair repeal repeat repent repetition
replace replacement replay replies reply replytestsession repo report
reports repos repose repository repr represent repro reproach
reproduce reproduction republic reputation request require resampler resamplestream
resampling rescue research resemble reservation reserve reset resident
residual resign resist resolution resolve resort resource respect
respond response rest restart restarts restaurant restore restrict
restructure resubmitting result results resume retain retire retries
retry retrying return reunion reuse rev reveal revenue
reverse reversed revert reverted reverting reverts review revise
revised revision revisions revoked reward rewiring reword reworded
rework rewrite rewritten rewrote rhythm ribbon rice rich
rid ride rider ridge rifle right rigid rim
ring rinse riot ripe rise risk rival river
rm road roar roast robe robot robust rock
rocket rod role roll rollback roof rookie room
root rope rose rot rotate rough round route
routine row royal rub rude ruff rug ruin
rule rules run runack running runs runtime rural
rush russian sack sad saddle safe safeguard safety
said sail saint sake salad salary sale salmon
salon salt salute same sample sanction sand sandbox
santiago sarah sat satellite satisfaction satisfied satisfy saturday sun
sauce saudi save saw say says scale scan
scandal scarcity scared scatter scenario scene schedule scheme
scholar school science scissors scope score scorn scout
scrap scrape scratch scream screen screw script scrub
sculpture sea seal seam seams search searchcontacts season
seat second secondary secret secretary section sector secure
security see seed seek seem seemed seems seen
seep sees seg segment seize select selection sell
semantics semen semester senate send sends senior sense
sensitive sent sentence sentences sentinel sentinels sep separate
september sequence serial series serious serve served serves
service session set sets settext settle setup seven
several severe severity sew sex shade shaft shake
shall shallow shame shape share shark sharp sharpening
she sheep sheet shelf shell shelter sheriff shield
shift shim shine ship shirt shock shoe shoot
shop shore short shot should shoulder shout show
showed shower shown shows shred shrink shrug shut
shy sibling sick side sigh sight sign signal
signature significance silence silent silk silly silver similar
simple simply simulation sin since sing singer single
sink sir sister sit site sits situation six
size ski skill skin skip skipped skipping skips
skirt skull sky slave sleep slender slice slide
slight slim sling slip slope slot slow slowly
slug sm small smart smell smile smirk smoke
smooth snack snake snap snapshot snapshots snare sneak
sneer sneeze sniff snore snow snug so soak
soap soccer social society sock soda sofa soft
software soil solar soldier sole solid solution solve
some something sometimes somewhere son song soon sophisticate
sophisticated sorrow sorry sort soul sound soup sour
source south southern space span spare spark spatial
speak speakcalls speaks spear spec special species specific
specifically specification specified specify specs spectacle speech speed
spell spend spends spent sphere spill spin spirit
spits split spoil spoke spoken sponsor spoon sport
spot spouse spray spread spring sprout spy square
squash squeeze stability stable stadium staff stage stair
stake stale staleness stall stalled stamp stamped stamps
stand standalone standard star stare start started starts
stash stashing state statement static station status stay
stayed stays steady steak steal steam steel
steep steer stem step stereo stern stick still
sting stir stock stomach stone stood stool stoop
stop stopped stops store storm story stove straight
strain strange strap strategic strategy stray stream street
strength stress stretch strict stride strike string strip
stroke stroll strong struct structural structure struggle stub
stubborn student students studio study stuff stumble stupid
style subject submit submodule subprocess substance subsystem succeed
success successful successor such sudden suffer sufficient suffix
suggest suit suite summarize summary summer summit sun
sunny super supermarket superproject supervisor supply support suppose
suppressed suppresses suppressing suppression supreme sure surface surgeon
surgery surprise surrender surround survey survive suspect sustain
swallow swamp swap swear sweat sweep sweet swell
swim swing switch sword syllable symbol symlink symptom
sync synced synchronous syntax synthetic system tab table
tabs tackle tag tagged tail take takes tale
talent talk talked talks tall tank tap tape
target task taste tattoo taught taxi teach teacher
team tear teardown technical technique technology teen telegram
telephone telescope television tell tells temp temperature template
temple temporary ten tend tendency tennis tension tent
term terminal terminate terminator terrible territory test testable
tests text than thank that thaw the
theater their theirs them theme themselves then theory
therapy there therefore these they thick thief thin
thing things think thinks third thirsty this thorough
those though thought thread threat three threshold throat
through throughout throw thumb tick ticket tide tie
tight tightening tile till timber time timeout tin
tiny tinyalsa tip tire title tmp to tobacco
thursday timestamp today toe together toggles toilet token told tolerance
tomato tomorrow tone tongue tonight too took tool
toolchain tooth top topic toss total touch tough
tour toward towards towel tower toxic toy trace
track trade tradeoff tragedy trailing train transcript transcripts
transfer transform transient transition translate transmit transport trap
travel tray tread treat treaty tree trend trial
tribe trick trickery tried tries trigger trim trio
trip trivial trivially troop trouble truce truck true
truly truncated truncates truncation trunk trust truth truthful
try tube tuition tumble tuna tune tunnel turkey
turn turnctx turned turngen turnresult turns tutor twenty
twice twin twist two type typical ugly ultimate
umbrella unable unambiguous unapproved unaware unblocked unchanged unchecked
uncle unclosed uncommitted unconditional unconditionally unconfigured undeletable under
understand understands understood undo unfair unfinished unfixed unfold
unfortunate ungated unguarded unified uniform uninitialised union unique
unit universal universe university unkillable unknown unlaunchable unless
unlike unlikely unlocked unmutated unpack unpackers unreachable unreadable
unregistered unrelated unreported unsaved unscoped unsigned until untouched
untracked untrusted unused unusual unverified unwinds unwrap unwrapped
up update updated updates upheld upload upon upstream
urban urge urls us usage use used useful
username uses using usual usually utility utils
vacation vacuity vacuous vacuum valid validate validated validates
validation validator valley value values van variant variants
various vary vast vector vectors vegetable vehicle vendor
venture venue venv verb verbatim verdict verification verifications
verified verifies verify verifying version very vessel vest
vet veteran via victim victory video view village
violate violation violations violence violin virtual virus visible
vision visit visual vital vivid vocab vocabulary vocal
voice volume volunteer vote vs vulnerable wage waist
wait waited waits wake walk walked walker
walkers walks walkthrough wall wander want wanted wants
war warm warn was wash waste watch watched
watches water wave way ways we weak weaken
weakened wealth weapon wear weather weave web webkit
webview webviews wedding weed week weekday weigh weird
welcome welfare well went were west wet whale
what whatever wheat wheel when whenever where whereas
whether which while whip whisper white whitelist whitespace
who whole wholesale whom whose why wide widened
widening widget widow wife wild will win wind
window wine wing winner wins winter wipe wire
wisdom wise wish with within without witness wolf
woman women won wonder wood wool word words
work worked worker workorder works workshop worktree worktrees
world worry worse worship worst worth would wound
wrap wrinkle wrist write writes written wrong wrote
xvfb yard yeah year years yell yellow yes
yesterday yet yield you young your yours yourself
youth zai zero zone zoo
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

# Adjectival participles (SPEC-69 fix-round Item 3): be + -ed where
# the participle predicates a state/property of the subject, not an
# action done to it — "is wired", "is served", "is uncommitted".
# Measured against the transcript corpus with
# scratch/spec69_passive_measure.py; the adjectival set below is the
# conservative core justified by that probe plus the triggering card.
# A following "by ..." phrase keeps the passive reading and still
# flags (see _check_passive).
_ADJECTIVAL_PARTICIPLES = frozenset({
    "wired", "served", "uncommitted", "fixed", "committed", "unfixed",
    "broken", "done", "finished", "closed", "stuck", "blocked",
    "available", "visible", "hidden", "present", "absent", "prepared",
    "configured", "installed", "removed", "added", "changed",
    "updated", "verified", "approved", "rejected", "merged",
})
_PASSIVE_RE = re.compile(
    r"\b(is|are|was|were|be|been|being)\s+(\w+ed)\b\s*(by\b)?",
    re.IGNORECASE,
)

# Non-Latin script ranges (spec §2.1), kept for naming the common cases
# in violation details. The check is INVERTED (see _check_non_english):
# any L* codepoint outside Latin is flagged even when it has no row
# here, so a living script missing from this table cannot pass as
# English. Deliberately NOT flagged: Latin Extended / accents,
# General Punctuation, arrows (2190-21FF), box-drawing (2500-257F),
# emoji — categories other than L* never trip non_english.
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

# Latin blocks, exempt from the inverted check: Basic Latin (ASCII),
# Latin-1 Supplement (accents), Latin Extended-A/B and Additional,
# IPA Extensions, Spacing Modifier Letters, Combining Diacritical
# Marks (Mn — also non-L*, but kept for clarity), and the Latin
# letters inside Alphabetic Presentation Forms (FB00-FB06 ligatures).
_LATIN_RANGES: tuple[tuple[int, int], ...] = (
    (0x0041, 0x005A), (0x0061, 0x007A),          # A-Z, a-z
    (0x00AA, 0x00AA), (0x00BA, 0x00BA),          # feminine/masculine ordinal
    (0x00C0, 0x00FF),                            # Latin-1 letters
    (0x0100, 0x024F),                            # Latin Extended-A/B
    (0x0250, 0x02AF),                            # IPA Extensions
    (0x02B0, 0x02FF),                            # Spacing Modifier Letters
    (0x1D00, 0x1D7F),                            # Phonetic Extensions
    (0x1E00, 0x1EFF),                            # Latin Extended Additional
    (0x2071, 0x2071), (0x207F, 0x207F),          # superscript i / n
    (0x2090, 0x209C),                            # subscript letters
    (0x212A, 0x212B),                            # Kelvin / Angstrom signs
    (0x2160, 0x2188),                            # Roman numerals (Nl)
    (0x2C60, 0x2C7F),                            # Latin Extended-C
    (0xA720, 0xA7FF),                            # Latin Extended-D
    (0xAB30, 0xAB6F),                            # Latin Extended-E
    (0xFB00, 0xFB06),                            # Latin ligatures
)
# Fullwidth letters (U+FF21-FF3A, U+FF41-FF5A) are deliberately NOT
# exempt: presentation forms of ASCII, not Latin prose — the shipped
# test flags fullwidth ｗｏｒｌｄ, and the Fullwidth range names them.


@dataclasses.dataclass(frozen=True)
class ProseViolation:
    rule: str          # "over_limit" | "non_english" | "sentence_length" | ...
    severity: str      # "hard" | "soft"
    detail: str        # one short human-readable line


@dataclasses.dataclass(frozen=True)
class ProseResult:
    char_count: int
    violations: tuple[ProseViolation, ...]
    limit: int = HARD_LIMIT_CHARS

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
        """The retry message, kept under the limit this result was
        checked against: the number and the cap derive from
        ``self.limit`` (audit MEDIUM #6 — under a configured smaller
        limit the correction must not itself trip over_limit), and
        truncation lands on a word boundary, never mid-word. Itself
        rule-compliant: every word is in PROSE_LEXICON or a
        derivation, no forbidden construct, no passive be+ed."""
        rules = ", ".join(v.rule for v in self.hard) or "over_limit"
        limit = self.limit if _valid_positive_int(self.limit) else HARD_LIMIT_CHARS
        text = (
            f"[prose note] Your last reply broke these rules: {rules}. "
            f"Reply again in plain English. Keep it under "
            f"{limit} characters. Use short sentences "
            f"with common approved words only."
        )
        # Cap comfortably under the limit; the full text is ~170 chars
        # at the default limit, so this only bites for tiny limits or
        # many hard rules. Under a small limit, fall back to a compact
        # form that still names the rules and the real limit; cut at
        # the last space before the cap (never mid-word).
        cap = min(900, limit - 1) if limit > 1 else 0
        if len(text) <= cap:
            return text
        # Progressively shorter forms; each still names the real limit.
        for candidate in (
            f"[prose note] {rules}. Under {limit} characters.",
            f"{rules}. Under {limit}.",
            f"Under {limit}.",
            str(limit),
        ):
            if len(candidate) <= cap:
                return candidate
        cut = text.rfind(" ", 0, cap + 1)
        return text[:cut] if cut > 0 else text[:cap]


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
# Closed fences first; an unclosed fence masks from its opening to
# end-of-text, so truncated/streamed output cannot leak code into the
# hard non_english rule (audit HIGH #1). Same-length masking either way.
_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~|```.*|~~~.*", re.DOTALL)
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


def _is_latin(codepoint: int) -> bool:
    return any(lo <= codepoint <= hi for lo, hi in _LATIN_RANGES)


def _non_english_script(ch: str) -> str | None:
    """Script name if *ch* is a non-English letter, else None.

    Inverted check (audit HIGH #2): flag every letter (unicodedata
    category L*) that is not Latin, named from _SCRIPT_RANGES when a
    row matches. Any other category — punctuation, symbols, marks,
    emoji, box-drawing — is never flagged, so accented Latin prose
    stays clean while Armenian/Georgian/Bengali/etc. cannot slip
    through for lack of a table row. Fullwidth letters (category Ll)
    are not in _LATIN_RANGES and are named via the Fullwidth row."""
    codepoint = ord(ch)
    named = _script_name(codepoint)
    if named is not None:
        return named
    if not unicodedata.category(ch).startswith("L"):
        return None
    if _is_latin(codepoint):
        return None
    # Name from the Unicode char name when the table has no row:
    # "GEORGIAN SMALL LETTER FI" -> "GEORGIAN".
    words = unicodedata.name(ch, "").split()
    return words[0] if words else "non-Latin"


def _check_non_english(masked: str) -> list[ProseViolation]:
    seen: dict[str, tuple[int, str]] = {}
    for idx, ch in enumerate(masked):
        script = _non_english_script(ch)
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
        # Adjectival participles predicate a state, not an action —
        # skip unless a "by ..." agent phrase restores the passive
        # reading (SPEC-69 fix-round Item 3).
        participle = m.group(2).lower()
        if participle in _ADJECTIVAL_PARTICIPLES and not m.group(3):
            continue
        out.append(ProseViolation(
            rule="passive_voice", severity="soft",
            detail=f"possible passive voice: {m.group(0)!r}",
        ))
        if len(out) >= MAX_REPORTED_VIOLATIONS:
            break
    return out


_IRREGULAR_CONTRACTIONS = frozenset({"won't", "can't", "shan't"})
_CONTRACTION_SUFFIXES = ("n't", "'s", "'re", "'ve", "'ll", "'d", "'m")


def _stem_approved(word: str, lexicon: frozenset[str]) -> bool:
    """One non-hyphenated word: lexicon hit, or an iterated derivation
    strip (-s/-es/-ed/-ing/-ly/-er/-est, with e-restoration and
    undoubling) reaches a lexicon root."""
    if not word:
        return True
    if word in lexicon:
        return True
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


def _is_approved(
    raw_token: str, lexicon: frozenset[str]
) -> bool:
    # raw_token is a whitespace-delimited token, punctuation stripped
    # by the caller at the ends only.
    if raw_token.startswith("@"):
        return True  # @mention: an agent handle, not prose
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
    if "-" in word:
        parts = [p for p in (part.strip("'\"") for part in word.split("-")) if p]
        if parts and all(_is_approved(part, lexicon) for part in parts):
            return True
        # fallback: the joined form (e.g. a lexicon compound)
        word = word.replace("-", "")
    if word in _IRREGULAR_CONTRACTIONS:
        return True
    if "'" in word:
        for suffix in _CONTRACTION_SUFFIXES:
            if word.endswith(suffix):
                stem = word[: -len(suffix)]
                if suffix == "n't":
                    stem += "n" if stem.endswith("ca") else ""
                if _stem_approved(stem, lexicon):
                    return True
                break
    return _stem_approved(word, lexicon)


def _strip_token_edges(raw: str) -> str:
    """Peel a leading/trailing non-alphanumeric run, order-independently.

    The old two-pass strip (fixed char set, then ``rstrip(".!?")``)
    leaked the closing paren whenever ANY char absent from the set
    sat between it and the word — ``(none).``, ``(none):``, ``(none)~``
    all tokenized to ``none)`` (SPEC-69 fix-round Item 1). Peeling to a
    fixed point in one loop is immune to ordering. Word-internal
    punctuation survives: peeling stops at the first alphanumeric, so
    ``don't`` keeps its apostrophe and a trailing ``'`` (quote) is
    removed only when it is not followed by a letter (``'word`` vs
    ``words'``). Digits count as token characters, so ``v1.2`` and
    ``a_b`` are never truncated; ``_is_approved`` then always-allows
    them via its ``_./:``/digit rules. A leading ``@`` is retained so
    an @mention still reaches ``_is_approved``'s always-allow rule.
    """
    lo, hi = 0, len(raw)
    if len(raw) > 1 and raw[0] == "@" and (raw[1].isalnum() or raw[1] == "_"):
        lo = 1
    while lo < hi and not (raw[lo].isalnum() or raw[lo] == "_"):
        lo += 1
    while hi > lo and not (raw[hi - 1].isalnum() or raw[hi - 1] == "_"):
        hi -= 1
    return raw[lo:hi]


def _check_unapproved(
    masked: str, lexicon: frozenset[str]
) -> list[ProseViolation]:
    unknown: list[str] = []
    seen: set[str] = set()
    for raw in masked.split():
        token = _strip_token_edges(raw)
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
        return ProseResult(char_count=char_count, violations=(),
                           limit=config.limit)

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
    return ProseResult(char_count=char_count, violations=tuple(violations),
                       limit=config.limit)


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
