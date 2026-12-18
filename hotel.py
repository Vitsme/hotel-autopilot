"""Runs the pretend hotel for a day through its API. Python 3.8+, no installs needed.

Usage:  python hotel.py
The key is read from HOTEL_KEY or key.txt (you are asked for it the first time).

Each loop:  read events -> read rooms -> plan rooms -> clean -> repair -> reply
Type "help" while it is running to see the manual commands.
"""
import json, os, queue, re, sys, threading, time, unicodedata
import urllib.error, urllib.request

BASE = os.environ.get("HOTEL_URL", "https://ai-interview.azzurrohotels.com/api/hotel/v1")
HERE = os.path.dirname(os.path.abspath(__file__))
SIZE = {"single": 1, "double": 2, "family": 3}
DAY_END = 22 * 60
CLEAN_MIN, REPAIR_MIN, WAIT_MIN = 30, 45, 30
REVIEW_MIN = 18                            # hotel minutes a reviewer has before an automatic reply


# ---------------------------------------------------------------- helpers
def minutes(value):
    """'14:30', '2:30pm', '3 pm' or '2026-01-01T14:30:00' -> minutes after midnight."""
    found = all_times(value)
    return found[0] if found else None


def all_times(value):
    out = []
    for h, m, half, h2, half2 in re.findall(
            r"(\d{1,2})[:.](\d{2})(?!\d)\s*([ap]\.?m)?|\b(\d{1,2})\s*([ap]\.?m)\b", str(value or "").lower()):
        hour, half = int(h or h2), (half or half2)[:1]
        if half:
            hour = hour % 12 + (12 if half == "p" else 0)
        if hour < 24:
            out.append(hour * 60 + int(m or 0))
    return out


def clock(m):
    return "--:--" if m is None else "%02d:%02d" % (m // 60, m % 60)


def date_of(value):
    m = re.search(r"\d{4}-\d{2}-\d{2}", str(value or ""))
    return m[0] if m else None


class Log:
    """Plain messages on screen; everything, including raw API data, in a file."""

    def __init__(self):
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        self.path = os.path.join(HERE, "logs", time.strftime("run-%Y%m%d-%H%M%S.jsonl"))
        self.file = open(self.path, "a", encoding="utf-8")
        self.lock = threading.Lock()

    def raw(self, kind, **data):
        with self.lock:
            self.file.write(json.dumps({"t": round(time.time(), 2), "kind": kind, **data},
                                       ensure_ascii=False, default=str) + "\n")
            self.file.flush()

    def say(self, now, text):
        try:
            print("[%s] %s" % (clock(now), text), flush=True)
        except UnicodeEncodeError:
            print("[%s] %s" % (clock(now), text.encode("ascii", "replace").decode()), flush=True)
        self.raw("say", hotel=clock(now), text=text)


class ApiError(Exception):
    def __init__(self, code, body):
        super().__init__("%s %s" % (code, body))
        self.code, self.body = code, body


class Api:
    """Stays under the 5 requests/second limit and retries temporary failures."""

    def __init__(self, key, log):
        self.key, self.log, self.last = key, log, 0.0
        self.now = None
        self.date = None

    def call(self, method, path, body=None, tries=4):
        error = ApiError(0, "no answer")
        for attempt in range(tries):
            time.sleep(max(0, self.last + 0.23 - time.time()))
            self.last = time.time()
            req = urllib.request.Request(
                BASE + path, method=method,
                data=None if body is None else json.dumps(body).encode(),
                headers={"Authorization": "Bearer " + self.key, "Accept": "application/json",
                         "Content-Type": "application/json", "User-Agent": "hotel-runner/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=6) as r:
                    out = json.loads(r.read().decode("utf-8") or "{}")
                if isinstance(out, dict) and out.get("hotel_time"):
                    self.now = minutes(out["hotel_time"])
                    self.date = date_of(out["hotel_time"]) or self.date
                if method == "POST" or path.startswith("/status"):
                    self.log.raw("api", method=method, path=path, body=body, answer=out)
                return out
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")[:500]
                error = ApiError(e.code, text)
                self.log.raw("api_error", method=method, path=path, body=body, code=e.code, answer=text)
                if e.code != 429 and e.code < 500:
                    raise error          # our request was refused; repeating won't help
                try:
                    wait = float(e.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                time.sleep(min(max(wait, 0.3 * (attempt + 1)), 5))
            except (OSError, ValueError) as e:   # timeout, dropped line, broken JSON
                error = ApiError(0, repr(e))
                self.log.raw("api_error", method=method, path=path, body=body, code=0, answer=repr(e))
                time.sleep(0.3 * (attempt + 1))
        raise error


# ---------------------------------------------------------------- reading English
FLOOR_WORDS = {"first": 1, "1st": 1, "ground": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
               "fourth": 4, "4th": 4, "top": 4, "highest": 4, "lowest": 1, "bottom": 1}
ROOM_RE = re.compile(r"\b([1-4]0[1-5])\b")


def floors_in(t):
    found = {int(x) for x in re.findall(r"\bfloors? ?([1-4])\b", t)}
    found |= {int(x) for pair in re.findall(r"\bfloors ([1-4]) (?:and|or|to|&) ([1-4])\b", t) for x in pair}
    found |= {FLOOR_WORDS[w] for w in re.findall(r"\b(%s)[ -]floor" % "|".join(FLOOR_WORDS), t)}
    return found


def has(t, pattern):
    return re.search(pattern, t) is not None


# Key words from other languages -> English, so the same rules work for every guest.
WORDS = [
    (r"no (funciona|funcionan|anda|va)\b|ne (marche|fonctionne)\w* (pas|plus)|marche (pas|plus)|fonctionne (pas|plus)|"
     r"funktionier\w* nicht|geht nicht|non funziona\w*|nao (funciona|esta funcionando)", "not working"),
    (r"\b(rot[oa]s?|averiad\w+|estropead\w+|casse\w*|en panne|kaputt|defekt|rott[oa]|guast\w+|quebrad\w+|avariad\w+)\b", "broken"),
    (r"\b(ducha|douche|dusche|doccia|chuveiro)\b", "shower"), (r"\b(inodoro|vater|toilettes?|wc|gabinetto|vaso sanitario)\b", "toilet"),
    (r"\b(agua|eau|wasser|acqua)\b", "water"), (r"\b(luz|lumiere|licht|luce|lampara|lampe|lampada|bombilla)\b", "light"),
    (r"\b(grifo|robinet|wasserhahn|rubinetto|torneira)\b", "tap"), (r"\b(puerta|porte|tur|porta)\b", "door"),
    (r"\b(ventana|fenetre|fenster|finestra|janela)\b", "window"), (r"\b(techo|plafond|decke|soffitto|teto)\b", "ceiling"),
    (r"calefaccion|chauffage|heizung|riscaldamento|aquecimento|aquecedor", "heating"),
    (r"aire acondicionado|climatis\w+|klimaanlage|aria condizionata|ar[- ]condicionado", "ac"),
    (r"\b(enchufe|prise|steckdose|presa|tomada)\b", "socket"), (r"\b(televis\w+|tele|fernseher)\b", "tv"),
    (r"\b(cerradura|serrure|schloss|serratura|fechadura)\b", "lock"), (r"\b(nevera|frigo\w*|kuhlschrank|geladeira)\b", "fridge"),
    (r"gotea|goteando|fuga|fuite|fuit\b|undicht|tropft|perde acqua|perdita|vazando|vazamento|pingando", "leak"),
    (r"atascad\w+|bouche\w*|verstopft|intasat\w+|entupid\w+", "blocked"),
    (r"agua caliente|eau chaude|warmes wasser|warmwasser|acqua calda|agua quente", "hot water"),
    (r"\bno hay\b|pas d[e']|\bkein\w*\b|non c'e|\bnao (ha|tem)\b", "no"),
    (r"\b(sucia|sucio|sale\b(?! muy| poca| agua)|schmutzig|sporc\w+|suja|sujo)", "dirty"),
    (r"ruido\w*|bruit\w*|\blarm\b|\blaut\w*|rumor\w+|barulho\w*|no (puedo|podemos) dormir|peux pas dormir|nicht schlafen|"
     r"non riesco a dormire|nao consigo dormir|musica|musique|\bmusik\b|gritando|gritos|crient|schreien|urlando|fiesta|\bfete\b", "noise loud"),
    (r"reembols\w+|devolucion|devuelv\w+|mi dinero|rembours\w+|mon argent|ruckerstatt\w*|erstattung|geld zuruck|rimbors\w+|"
     r"miei soldi|meu dinheiro|compensacion", "refund money back"),
    (r"\b(llegar\w*|llego|llegamos|arriver\w*|ankomm\w*|ankunft|komme\w* an|arriver\w+|arrivo|chegar\w*|chego)\b[^.]{0,50}"
     r"\b(tarde|retras\w+|tard|retard|spat\w*|tardi|ritardo|atras\w+)\b|"
     r"\b(retras\w+|retard\w*|verspat\w+|ritardo|atras\w+)\b", "arriving late delayed"),
    (r"(llegar|entrar|check-?in|arriver|einchecken|ankommen|arrivare|chegar)[^.]{0,30}(temprano|antes|plus tot|fruher|prima|presto|mais cedo)|"
     r"(temprano|plus tot|fruher|mais cedo)[^.]{0,30}(llegar|entrar|check-?in|arriver|einchecken|ankommen|chegar)", "early check-in"),
    (r"\b(perdi|he perdido|perdu|verloren|perso|olvid\w+|oubli\w+|vergessen|dimenticat\w+|esqueci)\b|he dejado|hemos dejado", "lost my"),
    (r"huele a (quemado|humo)|olor a (quemado|humo)|odeur de (brule|fumee)|sent le brule|riecht (verbrannt|nach rauch)|"
     r"odore di (bruciato|fumo)|cheiro (de|a) (queimado|fumaca|fumo)|quemado|brule\b|verbrannt|bruciato|queimado", "burning smell"),
    (r"(huele|olor) a gas|odeur de gaz|riecht nach gas|gasgeruch|odore di gas|cheiro de gas", "smell of gas"),
    (r"\b(humo|fumee|rauch|fumo|fumaca)\b", "smoke from"), (r"\b(fuego|incendio|incendie|feuer|brennt)\b", "on fire"),
    (r"chispas?|etincelles?|funken|scintill\w+|faiscas?", "spark"),
    (r"herid\w+|lastimad\w+|bless[eé]\w*|verletzt|ferit\w+|machucad\w+|sangr\w+|saigne|blutet|sanguin\w+", "hurt bleeding"),
    (r"(me|se) (he |ha )?(cai|caido|cayo)|tombe\w*\b|gesturzt|cadut\w+|\bcaiu\b|resbal\w+|gliss\w+|rutschig|scivol\w+|escorreg\w+", "fell slippery"),
    (r"peligro\w*|dangereu\w+|gefahrlich|pericolos\w+|perigos\w+", "danger"), (r"medico|medecin|\barzt|ambulan\w+|krankenwagen", "doctor"),
    (r"cristal\w* roto\w*|vidrio\w* roto\w*|verre casse|glasscherben|vetro rotto|vidro quebrado", "broken glass"),
    (r"silla de ruedas|fauteuil roulant|rollstuhl|sedia a rotelle|cadeira de rodas", "wheelchair"),
    (r"escaleras|escaliers?|treppen?\b|\bscale\b|escadas", "no stairs"),
    (r"planta baja|rez-de-chaussee|erdgeschoss|piano terra|terreo", "ground floor"),
    (r"(planta|piso|etage) (alt[oa]|eleve)|etage eleve|hohe\w* (stock|etage)|piano alto|andar alto", "high floor"),
    (r"miedo a las alturas|vertige|hohenangst|paura dell'altezza|medo de altura", "scared of heights"),
    (r"desayuno|petit[- ]dejeuner|fruhstuck|colazione|cafe da manha|a que hora|quelle heure|wie viel uhr|um wieviel|a che ora|que horas", "breakfast what time ?"),
]
FOREIGN = (r"\b(el|la|los|las|una|mi|en|esta|hay|por|para|con|que|puede\w*|le|les|une|est|je|nous|dans|pour|avec|der|die|das|ist|"
           r"ich|wir|und|nicht|mein\w*|il|sono|della|nella|non|mia|meu|minha|nao|uma|voce|nuestr\w+|tiene\w*|vuelo|madre|padre|usa|silla|quiero|hola|bonjour|notre|hallo|bitte|unser\w*|zimmer|"
           r"habitacion|chambre|camera|quarto|vol|kya|hai|mera|nahi|kamra)\b")


def english(text):
    """Lower case, no accents, with English key words added for other languages."""
    t = (text or "").lower().replace("\u2019", "'")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    if len(re.findall(FOREIGN, t)) < 2 and not re.search("[\u00bf\u00a1]", text or ""):
        return t
    return t + " . " + " ".join(en for pattern, en in WORDS if re.search(pattern, t))


def read_wishes(text):
    """Turns a comment into room rules. 'seen' is False if nothing was recognised."""
    t = english(text)
    w = {}
    if not t.strip():
        return w
    no_need = has(t, r"(no longer|don't|do not|doesn't|not) (need|require|use|using)[^.]{0,25}(wheelchair|step|ground|lift)")
    if not no_need and has(t, r"wheel ?chair|step[- ]free|mobility|crutch|walking (stick|frame)|walker\b|"
                              r"(can't|cannot|can not|unable to|hard to|difficult|trouble|struggle|avoid|no|without|not)"
                              r"[^.]{0,30}(stairs|steps|climb)|(stairs|steps)[^.]{0,25}(difficult|hard|problem|trouble|impossible|not possible|too much|pain)|"
                              r"(broke|broken|bad|sore|injured|sprained|replace\w*|surgery|operation)[^.]{0,25}(leg|knee|ankle|foot|hip)|"
                              r"(leg|knee|ankle|foot|hip)[^.]{0,25}(surgery|operation|broken|injur|replac|bad)"):
        w["step_free"] = True
    if has(t, r"(scared|afraid|fear|terrified|nervous|uncomfortable|don't like|hate)[^.]{0,20}(height|high)|vertigo|"
              r"\b(low|lower)\b[^.]{0,12}floor|low down|near(est)? the ground|close to the ground"):
        w["low"] = True
    if has(t, r"\b(high|higher|upper)\b[^.]{0,12}floor|high up|as high as|\bview\b") and not w.get("low"):
        w["high"] = True
    for m in re.finditer(r"[^.;!?]*\bfloors?\b[^.;!?]*", t):
        part, fl = m[0], floors_in(m[0])
        if fl:
            bad = has(part, r"\b(not|avoid|except|anything but|don't|never|other than)\b")
            if has(part, r"(nothing|not|no|never|don't|nowhere)[^.]{0,25}(above|higher than|over)"):
                bad, fl = False, set(range(1, max(fl) + 1))
            elif has(part, r"(nothing|not|no|never|don't)[^.]{0,25}(below|lower than|under)"):
                bad, fl = False, set(range(min(fl), 5))
            elif has(part, r"floor[^.]{0,8} or (higher|above|up)|or (higher|above)|(at least|above) (the )?\w+ ?floor"):
                fl = set(range(min(fl), 5))
            elif has(part, r"or (lower|below)"):
                fl = set(range(1, max(fl) + 1))
            w.setdefault("avoid_floors" if bad else "floors", set()).update(fl)
    for m in re.finditer(r"[^.;!?]*\b[1-4]0[1-5]\b[^.;!?]*", t):
        part, rooms = m[0], {int(x) for x in ROOM_RE.findall(m[0])}
        if has(part, r"next (to|door)|near|close to|beside|adjacent|same floor|opposite"):
            w.setdefault("near_rooms", set()).update(rooms)
        elif has(part, r"\b(not|avoid|except|anything but|don't|never|other than|away from)\b"):
            w.setdefault("avoid_rooms", set()).update(rooms)
        else:
            w.setdefault("rooms", set()).update(rooms)
    if has(t, r"next (to|door)|near\b|close to|beside|adjacent|same floor|together with|alongside"):
        w["near_text"] = t           # the planner looks for a guest or booking name in it
        if has(t, r"same floor"):
            w["same_floor"] = True
    if has(t, r"(far|away) from"):
        w["away_text"] = t
        w.pop("near_text", None)
    n = re.search(r"\b(three|four|five|3|4|5) (of us|people|adults|guests|persons)\b", t)
    if n or has(t, r"family room|extra bed|(two|2|three|3) (kids|children)"):
        w["min_size"] = 3
    elif has(t, r"\b(two|2) (of us|people|adults|guests|persons)\b|double (room|bed)|"
                r"my (wife|husband|partner|girlfriend|boyfriend)[^.]{0,25}(join|come|coming|with me|too|as well)"):
        w["min_size"] = 2
    if has(t, r"(bigger|larger) (room|bed)|more space|one size up"):
        w["bigger"] = True
    return w


SAFETY = (r"smell\w* (of )?(gas|smoke|burning)|(gas|burning|smoke|smoky) smell|gas leak|\bon fire\b|\bfire\b(?! ?place)|flames?|"
          r"smoke (is )?(coming|from|in)|burning|spark|electric(al)? shock|shocks?\b|exposed (wire|cable)|bare wire|loose wire|"
          r"live wire|(water|leak\w*|drip\w*)[^.]{0,40}(socket|plug|light|electric|switch|fuse|outlet)|"
          r"(socket|plug|light|electric\w*|switch)[^.]{0,40}(water|leak|drip|wet|hot\b|smok)|"
          r"injur|bleed|blood|\bhurt|unconscious|faint|collapsed|chest pain|can't breathe|trouble breathing|"
          r"ambulance|paramedic|doctor|emergency|broken glass|shattered|smashed|slipp(ed|ery)|tripp(ed|ing)|fell\b|fallen|"
          r"about to fall|going to fall|come loose|coming loose|hanging (off|by|from|down|loose)|ceiling[^.]{0,30}(fall|collaps|sag|crack|com)|"
          r"threaten|weapon|knife|attack|violent|unsafe|danger|carbon monoxide|allergic reaction|stuck in the (lift|elevator)|"
          r"someone (could|will|might)[^.]{0,20}(hurt|fall|slip|trip)")
BROKEN = (r"broken?\b|broke\b|not work|n't work|stopp?ed work|doesn't (turn|open|close|lock|flush|drain|switch)|"
          r"won't (turn|open|close|shut|lock|flush|drain|start|switch|stop|come)|can't (turn|open|close|shut|lock|switch)|"
          r"leak|drip|flood|block(ed|age)|clog|overflow|no (hot )?water|no power|no electric|no heat|no light|faulty|"
          r"out of order|jammed|stuck|dead\b|cracked|loose|flicker|cold (shower|water)|water[^.]{0,15}cold|spark|"
          r"freezing|boiling hot|keeps (turning|switching|tripping)|stays (cold|hot)|come off|came off|fell off|ceiling|rattl|"
          r"exposed|gas|burning|only cold")
THINGS = (r"tap\b|shower|toilet|sink|basin|bath|pipe|water|heat|radiator|air ?con|\bac\b|a/c|\bfan\b|light|lamp|bulb|socket|plug|"
          r"switch|power|electric|\btv\b|television|remote|door|lock|window|blind|curtain|fridge|kettle|bed\b|chair|"
          r"wardrobe|drawer|shelf|ceiling|wall|boiler|drain|safe\b|hair ?dryer|wire|cable|thermostat|phone|mirror|glass|gas|vent")


def read_message(text):
    """-> (topics, escalate, needs_repair)"""
    t = english(text)
    topics = set()
    safety = has(t, SAFETY) and not has(t, r"(nobody|no one|not|isn't|no) (is |was |been )?(hurt|injured|danger\w*|an emergency)")
    if not safety and has(re.sub(r"(nobody|no one|not|isn't|no) (is |was |been )?(hurt|injured|danger\w*|an emergency)", "", t), SAFETY):
        safety = True
    broken = (has(t, BROKEN) and has(t, THINGS)) or has(t, r"burning smell|smell\w* (of )?(gas|burning)")
    if has(t, r"refund|money back|compensat|reimburs|discount|(don't|not|won't|shouldn't|refuse)[^.]{0,20}pay\b|"
              r"charged (me )?(twice|too much|double)|overcharged|partial credit|(some|some ?thing|money) off|give me back|"
              r"take (it |something |some |money )?off (the|my) bill"):
        topics.add("refund")
    if has(t, r"\bnois|\bnoise|loud|music|party|partying|shouting|banging|screaming|can't sleep|cannot sleep|can not sleep|stamping|stomping|thumping|barking|keeping (us|me) (awake|up)|snoring"):
        topics.add("noise")
    if not has(t, r"late check(ing)?[- ]?out|check(ing)? ?out[^.]{0,15}late") and has(t, r"(arriv|get(ting)? there|be there|check(ing)?[- ]?in|reach|land|flight|train|plane|traffic)[^.]{0,60}"
              r"(late|delay|after \d|not before|stuck)|(late|delay\w*)[^.]{0,50}(arriv|check|flight|train|plane|get there|be there)|"
              r"running late|running behind|hold (my|our|the) (room|booking)"):
        topics.add("late_arrival")
    if has(t, r"check(ing)?[- ]?in[^.]{0,20}(at \d+[^.]{0,10})?(instead of|rather than)|(check[- ]?in|arrive)[^.]{0,15}(around|at|by) (noon|midday|lunch)|early check(ing)?[- ]?in|check(ing)?[- ]?in[^.]{0,20}(early|earlier|before)|arriv\w*[^.]{0,25}(early|earlier)|"
              r"(early|earlier)[^.]{0,25}(arriv|check[- ]?in|room|get in)|(room|it)[^.]{0,15}ready (early|earlier|before)|"
              r"(drop|get) [^.]{0,20}(in|into)[^.]{0,20}(early|earlier|before)|before (the )?(normal |usual |official )?check[- ]?in|"
              r"(get|go|come|move) in(to)?\b[^.]{0,45}(early|earlier|before|sooner)|check[- ]?in[^.]{0,20}sooner"):
        topics.add("early_checkin")
    if has(t, r"\blost\b|left (my|our|a|an|the|his|her|some)\b|left [^.]{0,30}(behind|in the room|in my room)|forgot(ten)? (my|our|a|the|to pack)|"
              r"missing (my|a)|can't find (my|our)|misplaced|lost property|has anyone (found|handed)|handed in|did you find"):
        topics.add("lost_property")
    dirty = has(t, r"dirty|filthy|stain|mould|mold|smell|stinks?|not (been )?clean|cockroach|bed ?bug|insect|no towels|hair in") or \
        (has(t, r"missing|there is no|there's no") and has(t, THINGS))
    if broken or dirty:
        topics.add("room_problem")
    if safety:
        topics.add("safety")
    asks = "?" in t
    if not topics or (asks and has(t, r"what time|where (is|can|do)|do you (have|offer|serve)|is there (a|an|any)|how (do|much|far)|"
                                      r"wi-?fi|breakfast (start|finish|end|time|includ|serv)|parking|pool|gym|can (you|i|we) (recommend|book|order|pay|leave)|late check-?out")):
        topics.add("question")
    return sorted(topics), bool(topics & {"refund", "safety"}), broken


def write_reply(topics, repair):
    parts = []
    if "safety" in topics:
        parts.append("Please keep well away from the problem and stay somewhere safe. If anyone is hurt or in immediate "
                     "danger, call the emergency services now. I have alerted the manager urgently.")
    if "room_problem" in topics:
        parts.append("I'm sorry about the problem in your room. " +
                     ("I am sending our repair person as soon as possible." if repair
                      else "I have passed this to our team so they can put it right."))
    if "noise" in topics:
        parts.append("I'm sorry you are being disturbed. We will look into the noise and ask for quiet.")
    if "refund" in topics:
        parts.append("I understand you are asking about money. Only a manager can decide this, so I have passed "
                     "your request to the manager, who will contact you.")
    if "late_arrival" in topics:
        parts.append("Thank you for telling us. We have noted your later arrival.")
    if "early_checkin" in topics:
        parts.append("We have noted that you would like to check in early. We will do our best, but it depends on a "
                     "clean room being free.")
    if "lost_property" in topics:
        parts.append("I'm sorry to hear about your missing item. We will ask the team to look for it and let you know.")
    if "question" in topics:
        parts.append("Thank you for your question. Reception will check and confirm the details with you.")
    return " ".join(parts)


CLOSED = (r"out of (use|order|service|action)|clos(e|ed|ing|ure)|shut|flood|burst|leak|no (hot )?(water|power|electric\w*|heating)|"
          r"(water|power|electric\w*) (is |will be |has )?(off|out|gone|cut|fail)|unsafe|not safe|unusable|evacuat|"
          r"(can't|cannot|can not|must not|don't|do not|not) (be )?(use|used|stay|sleep|put)|"
          r"move (all |any |the |every )?(guest|people|everyone|them|anyone)|(must|need to|has to|have to) be (empty|emptied|vacated)|"
          r"turned off|switched off|cut off|(nobody|no one|no guests?|without guests?)\b|\bempty\b|\bvacant\b|"
          r"keep[^.]{0,30}(free|clear)|(guests?|everyone|people)[^.]{0,30}(out|moved|another room|leave)|"
          r"pest|bed ?bugs|gas leak|fire|damage|fail|broken")


def read_notice(text):
    t = text.lower().replace("\u2019", "'")
    n = {"lift": has(t, r"\b(lift|elevator)s?\b"), "rooms": set(), "deadline": None, "cleaners": None, "understood": False, "dirty_ok": False}
    for a, b in re.findall(r"\b([1-4]0[1-5]) ?(?:-|to|through|\u2013) ?([1-4]0[1-5])\b", t):
        n["rooms"].update(r for r in range(int(a), int(b) + 1) if 1 <= r % 100 <= 5)
    n["rooms"].update(int(x) for x in ROOM_RE.findall(t))
    if not n["rooms"]:
        for f in floors_in(re.sub(r"\b(to|onto) (the )?(floor \d|\w+ floor)", "", t)):
            closed = [f]
            if has(t, r"(above|higher than|over) (that|this|the \w+|floor)"):    # "nobody above floor 3"
                closed = range(f + 1, 5)
            elif has(t, r"(below|lower than|under) (that|this|the \w+|floor)"):
                closed = range(1, f)
            for c in closed:
                n["rooms"].update(range(c * 100 + 1, c * 100 + 6))
    times = all_times(t)
    by = re.search(r"(?:by|before|until|no later than) (\d.*)", t)
    n["deadline"] = (minutes(by[1]) if by else None) or (max(times) if times else None)
    if n["lift"]:                      # floors are still usable, but not for everyone
        n["rooms"], n["understood"] = set(), has(t, r"broke|not work|out of|stopp|fail|stuck|repair|service|off\b")
    elif n["rooms"] and has(t, CLOSED):
        n["understood"] = True
    else:
        n["rooms"] = set()
    n["dirty_ok"] = has(t, r"flood|burst|unsafe|gas leak|on fire|evacuat")
    if "cleaner" in t:
        if has(t, r"(only )?(one|1) cleaner|(a|one of (the|our|your)) cleaners? (has|is|went|can't|called)|lost a cleaner"):
            n["cleaners"], n["understood"] = 1, True
        elif has(t, r"no cleaners|both cleaners"):
            n["cleaners"], n["understood"] = 0, True
    return n


# ---------------------------------------------------------------- planning
def hungarian(cost):
    """Cheapest one-to-one match of rows to columns (rows <= columns)."""
    n, m, inf = len(cost), len(cost[0]), float("inf")
    u, v, p, way = [0] * (n + 1), [0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [inf] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            p[j0] = p[way[j0]]
            j0 = way[j0]
    out = [None] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


class Hotel:
    def __init__(self, api, log):
        self.api, self.log = api, log
        self.after, self.seen = 0, set()
        self.rooms, self.bookings, self.changes = {}, {}, {}
        self.cancelled, self.out, self.arrived, self.extra = set(), set(), {}, {}
        self.assigned = {}                 # booking -> room we or the report gave it
        self.sent_assign = {}              # booking -> (room, wall time)
        self.dirty_since, self.clean_sent = {}, {}
        self.messages, self.done_msgs = {}, set()
        self.repairs, self.repair_busy = [], None      # [(due, room)], (room, started)
        self.cleaners, self.blocked, self.dirty_ok = 2, set(), False
        self.evac_deadline, self.never_move = None, set()
        self.bookings_at, self.plan = -999, {}
        self.notices, self.told = [], set()
        self.commands = queue.Queue()
        self.file_lines = 0
        self.lift_broken = False
        self.reviewed_wishes = {}          # booking -> room rules set by a reviewer
        self.reviewed_msgs = {}            # message -> (topics, escalate, repair) set by a reviewer

    @property
    def now(self):
        return self.api.now if self.api.now is not None else 360

    def say(self, text):
        self.log.say(self.api.now, text)

    def once(self, key, text):
        if key not in self.told:
            self.told.add(key)
            self.say(text)

    # ---- reading the hotel
    def read_events(self):
        for _ in range(40):
            out = self.api.call("GET", "/events?after=%s" % self.after)
            events = out.get("events") or out.get("items") or out.get("data") or []
            for e in events:
                if e.get("event_id") in self.seen:
                    continue
                self.seen.add(e.get("event_id"))
                self.log.raw("event", event=e)
                try:
                    self.on_event(e)
                except Exception as err:       # one odd event must not stop the hotel
                    self.say("Could not handle event %s: %r" % (e.get("type"), err))
            nxt = out.get("next")
            if nxt is None or nxt == self.after:
                break
            self.after = nxt
            if len(events) < 50:
                break

    def on_event(self, e):
        kind, d = e.get("type"), e.get("data") or {}
        if not isinstance(d, dict):
            d = {"text": str(d)}
        when = minutes(e.get("occurred_at"))
        when = self.now if when is None else when
        bid = d.get("booking_id") or (d.get("booking") or {}).get("booking_id")
        if kind == "booking.created":
            info = d.get("booking") if isinstance(d.get("booking"), dict) else d
            self.bookings.setdefault(bid, {}).update(info)
            self.bookings_at = -999
            self.say("New booking %s %s" % (bid, info.get("room_type", "")))
        elif kind == "booking.changed":
            ch = d.get("changes") or d.get("changed") or d.get("change")
            if isinstance(ch, list):
                ch = {c.get("field"): c.get("to", c.get("new", c.get("value"))) for c in ch if isinstance(c, dict)}
            if not isinstance(ch, dict):
                ch = {d["field"]: d.get("to", d.get("new", d.get("value")))} if d.get("field") else \
                     {k: v for k, v in d.items() if k != "booking_id"}
            if "field" in ch:
                ch = {ch["field"]: ch.get("to", ch.get("new", ch.get("value")))}
            ch = {k: (v.get("to", v.get("new", v)) if isinstance(v, dict) else v) for k, v in ch.items()}
            store = self.changes.setdefault(bid, {})
            for k, v in ch.items():
                if k not in store or store[k][0] <= when:
                    store[k] = (when, v)
            self.say("Booking %s changed: %s" % (bid, ch))
        elif kind == "booking.cancelled":
            self.cancelled.add(bid)
            self.assigned.pop(bid, None)
            self.say("Booking %s cancelled" % bid)
        elif kind == "guest.arrived":
            self.arrived[bid] = when
            self.say("Guest arrived: %s" % bid)
        elif kind == "guest.checked_out":
            self.out.add(bid)
            self.assigned.pop(bid, None)
            if d.get("room"):
                self.dirty_since[int(d["room"])] = when
        elif kind == "message.received":
            self.messages[d["message_id"]] = (when, bid, d.get("text") or "")
        elif kind == "cleaning.finished":
            self.clean_sent.pop(int(d["room"]), None)
            self.dirty_since.pop(int(d["room"]), None)
        elif kind == "repair.finished":
            room = int(d["room"])
            if self.repair_busy and self.repair_busy[0] == room:
                self.repair_busy = None
            self.repairs = [r for r in self.repairs if r[1] != room or r[0] - 120 > when]
            self.say("Repair finished in %s" % room)
        elif kind == "notice":
            self.on_notice(d.get("text") or json.dumps(d))

    def on_notice(self, text):
        n = read_notice(text)
        self.notices.append(text)
        print("\a\n" + "=" * 70, flush=True)
        self.say("NOTICE: " + text)
        if n["understood"]:
            if n["lift"]:
                self.lift_broken = True
                self.evac_deadline = n["deadline"]
                self.say("My reading: guests who cannot use stairs must be on floor 1")
            if n["rooms"]:
                self.blocked |= n["rooms"]
                self.dirty_ok = n["dirty_ok"]
                self.evac_deadline = n["deadline"]
                self.say("My reading: stop using rooms %s, move their guests by %s" % (sorted(n["rooms"]), clock(n["deadline"])))
            if n["cleaners"] is not None:
                self.cleaners = n["cleaners"]
                self.say("My reading: %s cleaner(s) working" % self.cleaners)
            self.say("CHECK THIS. If it is wrong, type: unblock ROOM  /  cleaners 2")
        else:
            self.say("I DO NOT UNDERSTAND THIS NOTICE. A person must act. Type: help")
        print("=" * 70 + "\n", flush=True)

    def read_rooms(self):
        out = self.api.call("GET", "/rooms")
        rows = out.get("rooms") if isinstance(out, dict) else out
        if not rows:
            return
        self.rooms = {int(r["room"]): r for r in rows}
        self.log.raw("rooms", hotel=clock(self.now), rooms=[
            [n, r.get("occupied_by"), r.get("clean"), r.get("cleaner_inside")] for n, r in self.rooms.items()])
        for n, r in self.rooms.items():
            if r.get("clean"):
                self.dirty_since.pop(n, None)
            else:
                self.dirty_since.setdefault(n, self.now)

    def read_bookings(self):
        if self.now - self.bookings_at < 12 and self.now >= self.bookings_at:
            return
        out = self.api.call("GET", "/bookings")
        rows = list(out.get("bookings") or [])
        for page in range(2, int(out.get("pages") or 1) + 1):      # the report comes in pages
            rows += self.api.call("GET", "/bookings?page=%d" % page).get("bookings") or []
        self.bookings_at = self.now
        self.log.raw("bookings", hotel=clock(self.now), bookings=rows)
        for b in rows or []:
            bid = b["booking_id"]
            self.bookings.setdefault(bid, {}).update(b)
            # the report can be old, so it only fills gaps in what we did ourselves
            if b.get("room") and bid not in self.assigned and bid not in self.cancelled and bid not in self.out:
                self.assigned[bid] = int(b["room"])

    def booking(self, bid):
        b = dict(self.bookings.get(bid, {}))
        b.update({k: v[1] for k, v in self.changes.get(bid, {}).items()})
        return b

    def room_of(self, bid):
        name = self.booking(bid).get("guest")
        for n, r in self.rooms.items():
            o = r.get("occupied_by")
            if isinstance(o, dict):
                o = o.get("booking_id")
            if o and o in (bid, name):
                return n
        return None

    # ---- choosing rooms
    def needs(self, bid):
        b = self.booking(bid)
        w = read_wishes(b.get("comment"))
        if bid in self.reviewed_wishes:
            w = dict(self.reviewed_wishes[bid])
        for k, v in self.extra.get(bid, {}).items():
            w[k] = v
        w["size"] = max(SIZE.get(str(b.get("room_type", "single")).lower(), 1), w.get("min_size", 1))
        if w.get("bigger"):
            w["size"] = max(w["size"], min(SIZE.get(str(b.get("room_type", "single")).lower(), 1) + 1, 3))
        w["floor1"] = bool(b.get("step_free")) or bool(w.get("step_free"))
        return w

    def linked_rooms(self, bid, text):
        """Rooms of other guests named in a comment such as 'near Mr Smith'."""
        found = set()
        for other in self.bookings:
            if other == bid or other in self.cancelled or other in self.out:
                continue
            name = str(self.booking(other).get("guest") or "").lower()
            last = name.split()[-1] if name.split() else ""
            if str(other).lower() in text or (name and name in text) or \
                    (len(last) > 2 and re.search(r"\b%ss?\b" % re.escape(last), text)):
                room = self.room_of(other) or self.plan.get(other) or self.assigned.get(other)
                if room:
                    found.add(room)
        return found

    def ready_at(self, n):
        r = self.rooms[n]
        o = r.get("occupied_by")
        if o:
            for bid in self.bookings:
                if self.room_of(bid) == n:
                    due = self.booking(bid).get("checkout_due")
                    if due and not (self.api.date and date_of(due) and date_of(due) > self.api.date):
                        return max(self.now, minutes(due)) + CLEAN_MIN + 12
                    if n in self.blocked:
                        return None
            return None
        if r.get("cleaner_inside"):
            return self.clean_sent.get(n, self.now) + CLEAN_MIN
        return self.now if r.get("clean") else self.now + CLEAN_MIN + 5

    def cost(self, d, n, ready):
        w, size = d["w"], SIZE.get(str(self.rooms[n].get("type")).lower(), 1)
        floor = int(self.rooms[n].get("floor") or n // 100)
        if n in self.blocked or ready is None or size < w["size"] or (w["floor1"] and floor != 1):
            return 9e6
        late = max(0, ready - d["when"])
        c = late * 25 + (30000 if late > WAIT_MIN - 4 else 0)
        c += (size - w["size"]) * 10 + (0 if w["floor1"] or floor != 1 else 6)
        miss = 0
        if w.get("rooms") and n not in w["rooms"]:
            miss += 1
        if n in w.get("avoid_rooms", ()) or floor in w.get("avoid_floors", ()):
            miss += 1
        if w.get("floors") and floor not in w["floors"]:
            miss += 1
        if w.get("low") and not w.get("floors"):
            miss += (floor - 1) * 0.5
        if w.get("high") and not w.get("floors"):
            miss += (4 - floor) * 0.5
        for other in d["near"]:
            miss += 0.6 * (floor != other // 100) + 0.1 * min(abs(n % 100 - other % 100), 4)
        for other in d["away"]:
            miss += 0.5 * (floor == other // 100)
        c += miss * 1200
        if self.assigned.get(d["bid"]) == n:
            c -= 6                          # do not swap rooms for no reason
        return c

    def demands(self):
        out = []
        for bid in list(self.bookings):
            if bid in self.cancelled or bid in self.out:
                continue
            b, here = self.booking(bid), self.room_of(bid)
            if str(b.get("status", "")).lower() in ("cancelled", "canceled", "no_show", "left", "checked_out", "departed"):
                continue
            if here:
                stairs = self.lift_broken and here // 100 != 1 and self.needs(bid)["floor1"]
                if (here not in self.blocked and not stairs) or bid in self.never_move:
                    continue
                due = minutes(b.get("checkout_due")) if b.get("checkout_due") else None
                if due is not None and self.evac_deadline and due + (0 if self.dirty_ok else 45) <= self.evac_deadline:
                    continue
                when, kind = self.now, "move"
            elif bid in self.arrived:
                waited = self.now - self.arrived[bid]
                if waited > WAIT_MIN + 5:
                    self.once(("lost", bid), "LOST: %s waited too long and has left" % bid)
                    continue
                when, kind = self.arrived[bid], "waiting"
            else:
                if not b.get("arrival_time") or b.get("checkout_due") and not b.get("arrival_time"):
                    continue
                if self.api.date and date_of(b["arrival_time"]) and date_of(b["arrival_time"]) != self.api.date:
                    continue
                when = minutes(b["arrival_time"])
                if when is None:
                    continue
                when, kind = max(when, self.now), "coming"
            w = self.needs(bid)
            near = set(w.get("near_rooms", ()))
            if w.get("near_text"):
                near |= self.linked_rooms(bid, w["near_text"])
            away = self.linked_rooms(bid, w["away_text"]) if w.get("away_text") else set()
            out.append({"bid": bid, "when": when, "kind": kind, "w": w, "near": near, "away": away})
        return out

    def make_plan(self):
        ready = {n: self.ready_at(n) for n in self.rooms}
        rooms = sorted(self.rooms)
        for _ in range(2):                  # second pass lets "near X" see where X is planned
            ds = self.demands()
            if not ds:
                self.plan = {}
                return ds, ready
            table = []
            for d in ds:
                none = {"waiting": 90000, "coming": 60000, "move": 50000}[d["kind"]]
                table.append([self.cost(d, n, ready[n]) for n in rooms] + [none] * len(ds))
            picks = hungarian(table)
            self.plan = {d["bid"]: rooms[p] for d, p in zip(ds, picks) if p < len(rooms)}
        return ds, ready

    def give_rooms(self):
        ds, ready = self.make_plan()
        order = {"waiting": 0, "move": 1, "coming": 2}
        used = set()
        for d in sorted(ds, key=lambda d: (order[d["kind"]], d["when"])):
            bid, n = d["bid"], self.plan.get(d["bid"])
            if not n:
                self.once(("noroom", bid, self.now // 60), "No suitable room yet for %s (%s)" % (bid, d["kind"]))
                continue
            r = self.rooms[n]
            if r.get("occupied_by") or not r.get("clean") or r.get("cleaner_inside") or n in used:
                continue
            last_room, last_time = self.sent_assign.get(bid, (None, 0))
            if d["kind"] == "coming":
                if self.assigned.get(bid) == n:
                    continue
            elif last_room == n and time.time() - last_time < 4:
                continue
            try:
                self.api.call("POST", "/assign", {"booking_id": bid, "room": n})
                used.add(n)
                self.assigned[bid] = n
                self.sent_assign[bid] = (n, time.time())
                b = self.booking(bid)
                self.say("Room %s -> %s (%s, %s)%s" % (n, bid, b.get("room_type"), d["kind"],
                                                       "  comment: " + b["comment"] if b.get("comment") else ""))
            except ApiError as e:
                self.say("Assign %s to %s refused: %s" % (n, bid, e))

    # ---- cleaning, repairs, messages
    def clean_rooms(self):
        inside = {n for n, r in self.rooms.items() if r.get("cleaner_inside")}
        for n, t in list(self.clean_sent.items()):
            if n not in inside and self.now - t > 6:
                self.clean_sent.pop(n)      # it never started, or it is finished
        busy = inside | set(self.clean_sent)
        wanted = {n: d for d in self.plan for n in [self.plan[d]]}
        todo = []
        for n, r in self.rooms.items():
            if r.get("clean") or r.get("occupied_by") or n in busy or (n in self.blocked and self.dirty_ok):
                continue
            bid = wanted.get(n)
            need = 9999
            if bid:
                need = -1 if bid in self.arrived else (minutes(self.booking(bid).get("arrival_time")) or 9999)
            overdue = self.dirty_since.get(n, self.now) + 240 - CLEAN_MIN
            todo.append((min(need, overdue), n))
        for _, n in sorted(todo):
            if len(busy) >= self.cleaners or self.now > DAY_END - 5:
                break
            try:
                self.api.call("POST", "/clean", {"room": n})
                self.clean_sent[n] = self.now
                busy.add(n)
                self.say("Cleaner -> %s" % n)
            except ApiError as e:
                self.once(("clean", n, self.now // 15), "Clean %s refused: %s" % (n, e))
                if e.code == 409:
                    break

    def send_repairs(self):
        if self.repair_busy and self.now - self.repair_busy[1] > REPAIR_MIN + 15:
            self.repair_busy = None
        if self.repair_busy or not self.repairs:
            return
        self.repairs.sort()
        due, n = self.repairs[0]
        try:
            self.api.call("POST", "/repair", {"room": n})
            self.repairs.pop(0)
            self.repair_busy = (n, self.now)
            self.say("Repair person -> %s" % n)
        except ApiError as e:
            self.once(("repair", n, self.now // 10), "Repair %s refused: %s" % (n, e))

    def answer_messages(self):
        todo = []
        for mid, (when, bid, text) in self.messages.items():
            if mid not in self.done_msgs:
                topics, escalate, broken = read_message(text)
                if mid in self.reviewed_msgs:
                    topics, escalate, broken = self.reviewed_msgs[mid]
                elif self.now - when < REVIEW_MIN:     # leave time for a reviewer, then answer anyway
                    self.once(("pending", mid), "PENDING %s from %s (room %s): %s  guess: %s %s %s" % (
                        mid, bid, self.room_of(bid), text, topics, escalate, broken))
                    continue
                todo.append((0 if "safety" in topics else 1, when, str(mid), mid, bid, text, topics, escalate, broken))
        for _, when, _, mid, bid, text, topics, escalate, broken in sorted(todo, key=lambda x: x[:3])[:5]:
            room = self.room_of(bid)
            fix = bool(broken and room)
            try:
                self.api.call("POST", "/reply", {"message_id": mid, "text": write_reply(topics, fix),
                                                 "topics": topics, "escalate": escalate})
            except ApiError as e:
                self.say("Reply to %s refused: %s" % (mid, e))
                if e.code == 0 or e.code == 429 or e.code >= 500:
                    continue
                if self.now - when > 20:            # answered before a restart
                    self.done_msgs.add(mid)
                    continue
            self.done_msgs.add(mid)
            self.say("Message from %s (room %s): %s" % (bid, room, text))
            if topics == ["question"] and len(re.findall(FOREIGN, text.lower())) >= 2:
                self.say("   CHECK: this message may be in another language")
            self.say("   -> %s%s%s" % (", ".join(topics), " ESCALATED" if escalate else "", " REPAIR" if fix else ""))
            if fix and room not in [r[1] for r in self.repairs] and not (self.repair_busy and self.repair_busy[0] == room):
                self.repairs.append((when + (0 if "safety" in topics else 120), room))
            if not room and bid not in self.arrived:
                wish = {k: v for k, v in read_wishes(text).items()
                        if k in ("step_free", "low", "high", "floors", "avoid_floors", "min_size")}
                if wish:
                    self.extra.setdefault(bid, {}).update(wish)
                    self.say("   -> room needs updated: %s" % wish)

    # ---- manual control
    HELP = """Commands (a person can step in at any time):
  block 201 202 / block floor 2   stop using rooms and move their guests out
  unblock 201                     use a room again
  assign BOOKING ROOM             give or move a guest to a room
  clean ROOM | repair ROOM        send someone now
  cleaners N                      how many cleaners are working
  stay BOOKING                    never move this guest
  want BOOKING {"floors": [1,2]}  correct how a comment was understood
  msg MESSAGE topics yes|no yes|no   correct a message: topics, escalate, repair
  rooms | plan | notice           show the current picture
  quit"""

    def run_commands(self):
        path = os.path.join(HERE, "commands.txt")      # commands can also be added to this file
        if os.path.exists(path):
            with open(path, encoding="utf-8-sig") as f:
                lines = f.read().splitlines()
            for line in lines[self.file_lines:]:
                self.commands.put(line.strip())
            self.file_lines = len(lines)
        while not self.commands.empty():
            p = self.commands.get().split()
            if not p:
                continue
            try:
                c, a = p[0].lower(), p[1:]
                if c in ("block", "unblock"):
                    if a and a[0].lower() == "floor":
                        rs = {n for n in self.rooms if n // 100 in map(int, a[1:])}
                    else:
                        rs = {int(x.strip(",")) for x in a}
                    self.blocked = self.blocked | rs if c == "block" else self.blocked - rs
                    self.say("Not using rooms: %s" % sorted(self.blocked))
                elif c == "assign":
                    self.api.call("POST", "/assign", {"booking_id": a[0], "room": int(a[1])})
                    self.assigned[a[0]] = int(a[1])
                    self.say("Assigned")
                elif c == "clean":
                    self.api.call("POST", "/clean", {"room": int(a[0])})
                    self.clean_sent[int(a[0])] = self.now
                elif c == "repair":
                    self.repairs.insert(0, (-1, int(a[0])))
                elif c == "cleaners":
                    self.cleaners = int(a[0])
                elif c == "want":            # want B123 {"floors": [1, 2], "min_size": 2}
                    w = json.loads(" ".join(a[1:]) or "{}")
                    self.reviewed_wishes[a[0]] = {k: set(v) if isinstance(v, list) else v for k, v in w.items()}
                    self.say("Reviewed wishes for %s: %s" % (a[0], w))
                elif c == "msg":             # msg M123 noise,refund yes no   (topics, escalate, repair)
                    self.reviewed_msgs[a[0]] = (sorted(a[1].split(",")), a[2] == "yes", a[3] == "yes")
                elif c == "stay":
                    self.never_move.add(a[0])
                elif c == "rooms":
                    for n, r in sorted(self.rooms.items()):
                        print(n, r.get("type"), "| guest:", r.get("occupied_by") or "-", "| clean" if r.get("clean") else "| DIRTY",
                              "| cleaner inside" if r.get("cleaner_inside") else "", "| BLOCKED" if n in self.blocked else "")
                elif c == "plan":
                    print(self.plan)
                elif c == "notice":
                    print("\n".join(self.notices) or "No notice yet")
                elif c == "quit":
                    raise SystemExit
                else:
                    print(self.HELP)
            except (ApiError, ValueError, IndexError) as e:
                print("That did not work:", e)

    # ---- main loop
    def finished(self):
        s = self.api.call("GET", "/status")
        text = json.dumps(s).lower()
        return s.get("finished") is True or s.get("done") is True or \
            str(s.get("status") or s.get("state") or "").lower() in ("finished", "done", "complete", "completed", "ended") or \
            '"finished": true' in text

    def run(self):
        loops = 0
        while True:
            start = time.time()
            steps = [self.read_events, self.read_rooms, self.read_bookings, self.run_commands,
                     self.answer_messages, self.give_rooms, self.clean_rooms, self.send_repairs]
            for step in steps:
                try:
                    step()
                except ApiError as e:
                    if e.code in (401, 403):
                        self.say("The key was refused: %s" % e)
                        return
                    self.once(("api", step.__name__, int(time.time()) // 5), "Problem in %s: %s" % (step.__name__, e))
                    if step in (self.read_events, self.read_rooms):
                        break               # never act on an old picture
                except Exception as e:
                    self.say("Unexpected problem in %s: %r" % (step.__name__, e))
            loops += 1
            if loops % 10 == 0:
                try:
                    if self.finished():
                        self.say("The day has finished.")
                        return
                except ApiError:
                    pass
            time.sleep(max(0, 0.9 - (time.time() - start)))


def get_key():
    key = os.environ.get("HOTEL_KEY")
    path = os.path.join(HERE, "key.txt")
    if not key and os.path.exists(path):
        key = open(path, encoding="utf-8").read().strip()
    if not key:
        key = input("Paste your hotel key and press Enter: ").strip()
        with open(path, "w", encoding="utf-8") as f:
            f.write(key)
    return key


def main():
    log = Log()
    open(os.path.join(HERE, "commands.txt"), "w").close()      # start with no old commands
    api = Api(get_key(), log)
    hotel = Hotel(api, log)
    print("Log file:", log.path)
    while True:                              # wait here until a day is started on the page
        try:
            s = api.call("GET", "/status")
            print("Status:", json.dumps(s))
            if not hotel.finished() and api.now is not None:
                break
        except ApiError as e:
            print("Waiting for a day to start...", e)
            if e.code in (401, 403) and "key" in str(e.body).lower():
                print("Check the key in key.txt")
        time.sleep(1.5)

    def listen():
        for line in sys.stdin:
            hotel.commands.put(line.strip())
    threading.Thread(target=listen, daemon=True).start()
    print("Running. Type help for manual commands.")
    try:
        hotel.run()
    except (KeyboardInterrupt, SystemExit):
        print("Stopped.")
    print("Log file:", log.path)


if __name__ == "__main__":
    main()
