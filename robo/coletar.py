"""Robô da Arca: busca as partidas competitivas na HenrikDev API e grava em data/partidas.json.

Além do placar de cada jogador, calcula a partir dos eventos da partida:
first kills e first deaths, multi-kills, clutches, KAST, trocas (trades),
plantas e defuses, abates por arma, rounds de ataque/defesa e pistolas.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# Jogadores da Arca. "nome" é como aparece no app; "contas" são os Riot IDs.
# Para mudar um nome ou incluir alguém, edite só esta lista.
# ---------------------------------------------------------------------------
JOGADORES = [
    {"nome": "Zowick", "contas": [("lebr0nj4mesz", "james"), ("Zowick4", "zowk")]},
    {"nome": "Dioninha", "contas": [("Zonik44", "Zok44")]},
    {"nome": "Jamal", "contas": [("JAMAL", "7109")]},
    {"nome": "Penhoto", "contas": [("Penhonho", "1227")]},
    {"nome": "VYN1PK", "contas": [("VYN1PK", "7361")]},
]

REGIAO = "br"
PLATAFORMA = "pc"
MODO = "competitive"
TAMANHO_PAGINA = 10             # a API limita em 10 por página
MINIMO_DA_ARCA = 3              # guarda partidas com 3, 4 ou 5 da Arca (o app separa a Arca completa [5] da incompleta [3 ou mais])
CONTA_FUNDO = ("JAMAL", "7109")  # conta usada para ir fundo no histórico (o Jamal está em toda partida do time)

# De-para de contas (quem jogou com outra conta). Fica em data/depara.json e é editado pela tela
# "Atualizar" do app. Cada regra diz: a conta X vira o jogador Y (opcionalmente só quando a conta Z
# está no mesmo time). Se Y não for da Arca, a pessoa entra como convidada com esse nome.
# "conta" e "junto" aceitam "nome#tag" ou só o nome. Se o arquivo não existir, valem as regras abaixo.
DEPARA_PADRAO = [
    {"conta": "zonik77", "nome": "Dioninha"},
    {"conta": "zonik44#zok44", "nome": "Zowick", "junto": "zonik77"},
    {"conta": "piuco#piu", "nome": "Dioninha"},
    {"conta": "zonik44#zok44", "nome": "Marreco", "junto": "piuco#piu"},
]
JANELA_TRADE_MS = 5000          # morte vingada em até 5 s conta como trade
VERSAO_RESUMO = 2               # sobe quando o formato do resumo muda (força recalcular)

# Nomes antigos que devem ser trocados nas partidas já guardadas
RENOMEAR = {"João": "Zowick"}

BASE = "https://api.henrikdev.xyz/valorant/v4/matches"
ARQUIVO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "partidas.json")
ARQUIVO_DEPARA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "depara.json")


def chave_conta(nome, tag):
    return (nome or "").strip().lower() + "#" + (tag or "").strip().lower()


MAPA_CONTAS = {}
for _j in JOGADORES:
    for _n, _t in _j["contas"]:
        MAPA_CONTAS[chave_conta(_n, _t)] = _j["nome"]
NOMES_ARCA = {_j["nome"].lower(): _j["nome"] for _j in JOGADORES}


def carregar_depara():
    """Lê data/depara.json (ou usa o padrão) e devolve a lista de regras já normalizada."""
    bruto = DEPARA_PADRAO
    try:
        with open(ARQUIVO_DEPARA, encoding="utf-8") as f:
            lido = json.load(f)
        bruto = lido.get("regras") if isinstance(lido, dict) else lido
        if not isinstance(bruto, list):
            raise ValueError("formato inesperado")
    except FileNotFoundError:
        pass
    except Exception as e:
        print("Aviso: data/depara.json inválido (%s); usando as regras padrão." % e)
        bruto = DEPARA_PADRAO
    regras = []
    for r in bruto:
        conta = (r.get("conta") or "").strip().lower()
        nome = (r.get("nome") or "").strip()
        junto = (r.get("junto") or "").strip().lower()
        if conta and nome:
            regras.append({"conta": conta, "nome": NOMES_ARCA.get(nome.lower(), nome), "junto": junto})
    return regras


REGRAS = carregar_depara()


def conta_bate(jogador, ref):
    """A conta do jogador é a indicada? ref = "nome#tag" ou só "nome"."""
    nome = (jogador.get("name") or "").strip().lower()
    if "#" in ref:
        return nome + "#" + (jogador.get("tag") or "").strip().lower() == ref
    return nome == ref


# ---------------------------------------------------------------------------
# Acesso à API, respeitando o limite da chave
# ---------------------------------------------------------------------------
def http_get(url, api_key, rotulo=""):
    """GET na HenrikDev respeitando o limite da chave. Devolve o JSON ou levanta erro."""
    for tentativa in range(4):
        req = urllib.request.Request(url, headers={"Authorization": api_key, "User-Agent": "arca-robo"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                corpo = json.loads(resp.read().decode("utf-8"))
                restante = resp.headers.get("X-RateLimit-Remaining")
                reset = resp.headers.get("X-RateLimit-Reset")
                if restante is not None and reset is not None and int(restante) < 12:
                    espera = int(reset) + 1
                    print("  pausa de %ss para respeitar o limite (restam %s)" % (espera, restante), flush=True)
                    time.sleep(espera)
                return corpo
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")[:300]
            if e.code == 429 and tentativa < 3:
                espera = int(e.headers.get("Retry-After") or e.headers.get("X-RateLimit-Reset") or 60)
                print("  limite atingido, aguardando %ss" % espera, flush=True)
                time.sleep(espera + 1)
                continue
            if e.code in (500, 502, 503, 504) and tentativa < 3:
                time.sleep(20)
                continue
            raise RuntimeError("HTTP %s em %s: %s" % (e.code, rotulo or url, txt))
    return {}


def q(x):
    return urllib.parse.quote(x, safe="")


def buscar(nome, tag, api_key, inicio=0):
    """Últimas partidas competitivas da conta, com todos os detalhes."""
    url = "%s/%s/%s/%s/%s?mode=%s&size=%d&start=%d" % (
        BASE, REGIAO, PLATAFORMA, q(nome), q(tag), MODO, TAMANHO_PAGINA, inicio)
    return http_get(url, api_key, "%s#%s" % (nome, tag)).get("data") or []


def buscar_armazenadas(nome, tag, api_key):
    """Lista (leve) de todas as partidas competitivas da conta guardadas na HenrikDev."""
    url = "https://api.henrikdev.xyz/valorant/v1/stored-matches/%s/%s/%s?mode=%s" % (REGIAO, q(nome), q(tag), MODO)
    dados = http_get(url, api_key, "histórico de %s#%s" % (nome, tag)).get("data") or []
    return [((d.get("meta") or {}).get("id"), (d.get("meta") or {}).get("started_at")) for d in dados if (d.get("meta") or {}).get("id")]


def buscar_detalhe(match_id, api_key):
    """Partida completa (com os eventos de abate) pelo id."""
    url = "https://api.henrikdev.xyz/valorant/v4/match/%s/%s" % (REGIAO, q(match_id))
    d = http_get(url, api_key, "partida %s" % match_id).get("data")
    if isinstance(d, list):
        d = d[0] if d else None
    return d


# ---------------------------------------------------------------------------
# Resumo de uma partida
# ---------------------------------------------------------------------------
def _pid(x):
    return (x or {}).get("puuid")


def diagnostico(partida):
    """Uma linha explicando por que a partida não entrou (quem da Arca estava no time e quem não é conhecido)."""
    meta = partida.get("metadata") or {}
    por_time = defaultdict(lambda: ([], []))
    for p in partida.get("players") or []:
        conta = "%s#%s" % (p.get("name"), p.get("tag"))
        quem = MAPA_CONTAS.get(chave_conta(p.get("name"), p.get("tag")))
        for r in REGRAS:
            if conta_bate(p, r["conta"]):
                quem = r["nome"]
        por_time[p.get("team_id")][0 if quem else 1].append(quem or conta)
    partes_t = ["%s: Arca=%s, outros=%s" % (t, ",".join(a) or "-", ",".join(o) or "-") for t, (a, o) in por_time.items()]
    return "%s %s (%s) | %s" % (meta.get("started_at"), (meta.get("map") or {}).get("name"), meta.get("queue", {}).get("id") if isinstance(meta.get("queue"), dict) else meta.get("mode"), " || ".join(partes_t))


def resumir(partida):
    meta = partida.get("metadata") or {}
    jogadores = partida.get("players") or []
    times = {t.get("team_id"): t for t in (partida.get("teams") or [])}
    rounds = sorted(partida.get("rounds") or [], key=lambda r: r.get("id", 0))
    kills = partida.get("kills") or []

    time_de = {}
    nome_de = {}       # puuid -> nome na Arca
    alias_de = {}      # puuid -> nome de convidado dado pelo de-para
    for p in jogadores:
        time_de[p.get("puuid")] = p.get("team_id")
        quem = MAPA_CONTAS.get(chave_conta(p.get("name"), p.get("tag")))
        if quem:
            nome_de[p.get("puuid")] = quem
    # de-para: as regras sem "junto" valem primeiro; as condicionais depois, e vencem
    for r in sorted(REGRAS, key=lambda r: 1 if r["junto"] else 0):
        for p in jogadores:
            if not conta_bate(p, r["conta"]):
                continue
            if r["junto"]:
                times_gatilho = {x.get("team_id") for x in jogadores if conta_bate(x, r["junto"])}
                if p.get("team_id") not in times_gatilho:
                    continue
            pid = p.get("puuid")
            if r["nome"].lower() in NOMES_ARCA:
                nome_de[pid] = r["nome"]
                alias_de.pop(pid, None)
            else:
                nome_de.pop(pid, None)
                alias_de[pid] = r["nome"]

    if not nome_de:
        return None
    contagem = defaultdict(int)
    for pid in nome_de:
        contagem[time_de.get(pid)] += 1
    time_arca = max(contagem, key=contagem.get)
    nome_de = {pid: n for pid, n in nome_de.items() if time_de.get(pid) == time_arca}
    if len(set(nome_de.values())) < MINIMO_DA_ARCA:
        return None

    # --- estatísticas por round, a partir dos eventos de abate ---
    por_round = defaultdict(list)
    for k in kills:
        por_round[k.get("round", 0)].append(k)
    for r in por_round:
        por_round[r].sort(key=lambda k: k.get("time_in_round_in_ms") or 0)

    est = defaultdict(lambda: defaultdict(int))     # puuid -> campo -> valor
    armas = defaultdict(lambda: defaultdict(int))   # puuid -> arma -> abates
    vivos_inicio = defaultdict(set)
    for p in jogadores:
        vivos_inicio[p.get("team_id")].add(p.get("puuid"))

    ids_rounds = [r.get("id", i) for i, r in enumerate(rounds)] or sorted(por_round)
    vencedor = {r.get("id", i): r.get("winning_team") for i, r in enumerate(rounds)}
    papel_venc = {r.get("id", i): (r.get("winning_team_role") or "") for i, r in enumerate(rounds)}

    time_info = {"ataque_v": 0, "ataque_t": 0, "defesa_v": 0, "defesa_t": 0, "pistola_v": 0, "pistola_t": 0}

    for pos, rid in enumerate(ids_rounds):
        ks = por_round.get(rid, [])
        abates_round = defaultdict(int)
        assist_round = set()
        mortos = {}            # vítima -> (tempo, matador)
        vingados = set()
        vivos = {t: set(v) for t, v in vivos_inicio.items()}
        clutch = {}            # time -> (jogador, nº de inimigos vivos)

        if ks:
            fk = ks[0]
            if _pid(fk.get("killer")) and time_de.get(_pid(fk.get("killer"))) != time_de.get(_pid(fk.get("victim"))):
                est[_pid(fk.get("killer"))]["fk"] += 1
                est[_pid(fk.get("victim"))]["fd"] += 1

        for k in ks:
            mat, vit = _pid(k.get("killer")), _pid(k.get("victim"))
            t = k.get("time_in_round_in_ms") or 0
            if mat and vit and time_de.get(mat) != time_de.get(vit):
                abates_round[mat] += 1
                arma = ((k.get("weapon") or {}).get("name")) or "Habilidade"
                armas[mat][arma] += 1
                # trade: quem matou agora vingou um colega morto há menos de 5 s por esta vítima
                for morto, (tm, quem_matou) in list(mortos.items()):
                    if quem_matou == vit and time_de.get(morto) == time_de.get(mat) and t - tm <= JANELA_TRADE_MS and morto not in vingados:
                        vingados.add(morto)
                        est[mat]["trade_k"] += 1
                        est[morto]["trocado"] += 1
            for a in (k.get("assistants") or []):
                if _pid(a):
                    assist_round.add(_pid(a))
            if vit:
                mortos[vit] = (t, mat)
                tv = time_de.get(vit)
                if tv in vivos:
                    vivos[tv].discard(vit)
                    # alguém ficou sozinho contra 1 ou mais inimigos?
                    if len(vivos[tv]) == 1 and tv not in clutch:
                        outro = [x for x in vivos if x != tv]
                        inimigos = sum(len(vivos[x]) for x in outro)
                        if inimigos >= 1:
                            clutch[tv] = (next(iter(vivos[tv])), inimigos)

        venc = vencedor.get(rid)
        for tv, (quem, n) in clutch.items():
            est[quem]["cl_t"] += 1
            if venc == tv:
                est[quem]["cl_v"] += 1
                if n > est[quem]["cl_max"]:
                    est[quem]["cl_max"] = n

        for pid in time_de:
            n = abates_round.get(pid, 0)
            if n >= 2:
                est[pid]["mk%d" % min(n, 5)] += 1
            if n or pid in assist_round or pid not in mortos or pid in vingados:
                est[pid]["kast"] += 1

        rd = rounds[pos] if pos < len(rounds) else {}
        if (rd.get("plant") or {}).get("player"):
            est[_pid(rd["plant"]["player"])]["plant"] += 1
        if (rd.get("defuse") or {}).get("player"):
            est[_pid(rd["defuse"]["player"])]["defuse"] += 1

        # ataque x defesa e pistolas, do ponto de vista da Arca
        papel = papel_venc.get(rid, "").lower()
        if venc and papel in ("attacker", "defender", "attack", "defense", "attackers", "defenders"):
            nos_venceu = venc == time_arca
            ataque_venc = papel.startswith("attack")
            nosso_ataque = ataque_venc if nos_venceu else not ataque_venc
            chave = "ataque" if nosso_ataque else "defesa"
            time_info[chave + "_t"] += 1
            if nos_venceu:
                time_info[chave + "_v"] += 1
        if pos in (0, 12) and venc:
            time_info["pistola_t"] += 1
            if venc == time_arca:
                time_info["pistola_v"] += 1

    nosso = times.get(time_arca) or {}
    r = nosso.get("rounds") or {}
    ganhos, perdidos = r.get("won", 0), r.get("lost", 0)
    n_rounds = (ganhos + perdidos) or len(rounds) or 1

    da_arca = {}
    for p in jogadores:
        pid = p.get("puuid")
        quem = nome_de.get(pid)
        if not quem:
            continue
        s = p.get("stats") or {}
        dano = s.get("damage") or {}
        eco = p.get("economy") or {}
        hab = p.get("ability_casts") or {}
        perf = p.get("performance") or {}
        e = est[pid]
        arm = armas[pid]
        da_arca[quem] = {
            "conta": "%s#%s" % (p.get("name"), p.get("tag")),
            "agente": (p.get("agent") or {}).get("name"),
            "rank": (p.get("tier") or {}).get("name"),
            "k": s.get("kills", 0), "d": s.get("deaths", 0), "a": s.get("assists", 0),
            "score": s.get("score", 0),
            "acs": round((s.get("score", 0) or 0) / n_rounds),
            "dano": dano.get("dealt", 0), "dano_rec": dano.get("received", 0),
            "hs": s.get("headshots", 0), "corpo": s.get("bodyshots", 0), "perna": s.get("legshots", 0),
            "fk": e["fk"], "fd": e["fd"],
            "mk2": e["mk2"], "mk3": e["mk3"], "mk4": e["mk4"], "mk5": e["mk5"],
            "cl_t": e["cl_t"], "cl_v": e["cl_v"], "cl_max": e["cl_max"],
            "kast": e["kast"], "trade_k": e["trade_k"], "trocado": e["trocado"],
            "plant": e["plant"], "defuse": e["defuse"],
            "gasto": (eco.get("spent") or {}).get("average"),
            "equip": (eco.get("loadout_value") or {}).get("average"),
            "habil": sum(v for v in hab.values() if isinstance(v, (int, float))),
            "armas": dict(sorted(arm.items(), key=lambda kv: -kv[1])[:6]),
            "hd_nota": perf.get("score"),
            "hd_grau": ((perf.get("ratings") or {}).get("grade")),
        }

    if ganhos == perdidos:
        resultado = "E"
    else:
        resultado = "V" if nosso.get("won") or ganhos > perdidos else "D"

    mvp = nome_de.get(_pid(meta.get("mvp")))
    convidados = [alias_de.get(p.get("puuid")) or "%s#%s" % (p.get("name"), p.get("tag")) for p in jogadores
                  if p.get("team_id") == time_arca and p.get("puuid") not in nome_de]
    return {
        "v": VERSAO_RESUMO,
        "inicio": meta.get("started_at"),
        "duracao_ms": meta.get("game_length_in_ms"),
        "mapa": (meta.get("map") or {}).get("name"),
        "temporada": (meta.get("season") or {}).get("short"),
        "rounds": n_rounds,
        "placar": [ganhos, perdidos],
        "resultado": resultado,
        "mvp": mvp,
        "time": time_info,
        "convidados": convidados,
        "jogadores": da_arca,
    }


# ---------------------------------------------------------------------------
def main():
    api_key = os.environ.get("HENRIK_API_KEY", "").strip()
    if not api_key:
        print("ERRO: secret HENRIK_API_KEY não configurado no repositório.")
        sys.exit(1)
    paginas = max(1, min(5, int(os.environ.get("PAGINAS", "1") or 1)))
    print("De-para: %d regras carregadas." % len(REGRAS), flush=True)

    try:
        with open(ARQUIVO, encoding="utf-8") as f:
            dados = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        dados = {}
    partidas = dados.get("partidas") or {}
    for _p in partidas.values():
        js = (_p or {}).get("jogadores") or {}
        for velho, novo in RENOMEAR.items():
            if velho in js and novo not in js:
                js[novo] = js.pop(velho)
            if (_p or {}).get("mvp") == velho:
                _p["mvp"] = novo
    antes = len(partidas)
    partidas = {k: v for k, v in partidas.items() if len((v or {}).get("jogadores") or {}) >= MINIMO_DA_ARCA}
    if len(partidas) < antes:
        print("Removidas %d partidas sem o time completo." % (antes - len(partidas)))

    novas, atualizadas, falhas, contas = 0, 0, 0, 0
    descartadas = set()
    for j in JOGADORES:
        for nome, tag in j["contas"]:
            contas += 1
            ok = False
            for pag in range(paginas):
                print("Buscando %s#%s (página %d)..." % (nome, tag, pag + 1), flush=True)
                try:
                    lista = buscar(nome, tag, api_key, inicio=pag * TAMANHO_PAGINA)
                except Exception as e:
                    print("  FALHA: %s" % e)
                    break
                ok = True
                if lista:
                    print("  mais recente na lista: %s" % max(((x.get("metadata") or {}).get("started_at") or "") for x in lista), flush=True)
                for p in lista:
                    mid = (p.get("metadata") or {}).get("match_id")
                    if not mid:
                        continue
                    try:
                        resumo = resumir(p)
                    except Exception as e:
                        print("  partida %s não pôde ser resumida: %s" % (mid, e))
                        continue
                    if resumo is None:
                        partidas.pop(mid, None)   # deixou de valer (ex.: depois de mudar o de-para)
                        if mid not in descartadas:
                            descartadas.add(mid)
                            ini = (p.get("metadata") or {}).get("started_at") or ""
                            if ini >= (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M"):
                                print("  descartada: " + diagnostico(p), flush=True)
                        continue
                    if mid not in partidas:
                        novas += 1
                    elif (partidas[mid] or {}).get("v") != VERSAO_RESUMO:
                        atualizadas += 1
                    partidas[mid] = resumo
                print("  %d partidas lidas" % len(lista))
                if len(lista) < TAMANHO_PAGINA:
                    break
                time.sleep(3)
            if not ok:
                falhas += 1
            time.sleep(3)

    if falhas == contas:
        print("ERRO: nenhuma conta respondeu. Verifique a chave e os Riot IDs.")
        sys.exit(1)

    # --- histórico antigo: partidas em que as contas dos 5 aparecem juntas ---
    if os.environ.get("HISTORICO", "nao").strip().lower() in ("sim", "true", "1"):
        # 1) Vai fundo no histórico da Riot por uma conta só: toda partida dos 5 juntos
        #    aparece no histórico de qualquer um deles, com os dados de todos.
        nome_f, tag_f = CONTA_FUNDO
        max_pag = int(os.environ.get("PAGINAS_FUNDO", "40") or 40)
        achadas = 0
        print("Indo fundo no histórico de %s#%s (até %d páginas)..." % (nome_f, tag_f, max_pag), flush=True)
        for pag in range(paginas, max_pag):
            try:
                lista = buscar(nome_f, tag_f, api_key, inicio=pag * TAMANHO_PAGINA)
            except Exception as e:
                print("  página %d: %s" % (pag + 1, e), flush=True)
                break
            if not lista:
                print("  fim do histórico na página %d" % (pag + 1), flush=True)
                break
            for p in lista:
                mid = (p.get("metadata") or {}).get("match_id")
                if not mid or mid in partidas:
                    continue
                try:
                    resumo = resumir(p)
                except Exception:
                    resumo = None
                if resumo:
                    partidas[mid] = resumo
                    novas += 1
                    achadas += 1
            mais_antiga = min(((p.get("metadata") or {}).get("started_at") or "") for p in lista)
            print("  página %d: %d partidas, mais antiga %s, %d novas dos 5 até agora" % (pag + 1, len(lista), mais_antiga[:10], achadas), flush=True)
            time.sleep(2)

        # 2) Também cruza o histórico guardado pela HenrikDev
        limite = int(os.environ.get("LIMITE_HISTORICO", "150") or 150)
        print("Buscando o histórico guardado de cada jogador...", flush=True)
        por_jogador = []
        datas = {}
        for j in JOGADORES:
            ids = set()
            for nome, tag in j["contas"]:
                try:
                    lista = buscar_armazenadas(nome, tag, api_key)
                except Exception as e:
                    print("  FALHA no histórico de %s#%s: %s" % (nome, tag, e), flush=True)
                    continue
                print("  %s#%s: %d partidas no histórico" % (nome, tag, len(lista)), flush=True)
                for mid, ini in lista:
                    ids.add(mid)
                    datas[mid] = ini or ""
                time.sleep(2)
            por_jogador.append(ids)
        conta_ids = defaultdict(int)
        for ids in por_jogador:
            for mid in ids:
                conta_ids[mid] += 1
        juntos = {mid for mid, n in conta_ids.items() if n >= MINIMO_DA_ARCA}
        faltam = sorted((m for m in juntos if m not in partidas), key=lambda m: datas.get(m, ""), reverse=True)
        print("Partidas com %d ou mais da Arca no histórico: %d (faltavam %d; buscando até %d)" % (MINIMO_DA_ARCA, len(juntos), len(faltam), limite), flush=True)
        for n, mid in enumerate(faltam[:limite], 1):
            try:
                det = buscar_detalhe(mid, api_key)
                resumo = resumir(det) if det else None
            except Exception as e:
                print("  partida %s: %s" % (mid, e), flush=True)
                continue
            if resumo:
                partidas[mid] = resumo
                novas += 1
            if n % 10 == 0:
                print("  %d de %d partidas antigas processadas" % (n, min(len(faltam), limite)), flush=True)
            time.sleep(1)

    saida = {
        "atualizado_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "jogadores": [j["nome"] for j in JOGADORES],
        "partidas": dict(sorted(partidas.items(), key=lambda kv: (kv[1] or {}).get("inicio") or "")),
    }
    os.makedirs(os.path.dirname(ARQUIVO), exist_ok=True)
    with open(ARQUIVO, "w", encoding="utf-8") as f:
        json.dump(saida, f, ensure_ascii=False, separators=(",", ":"))
    print("Pronto: %d novas, %d recalculadas, %d no total, %d contas com falha." % (novas, atualizadas, len(partidas), falhas))


if __name__ == "__main__":
    main()
