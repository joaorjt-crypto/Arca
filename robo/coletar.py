"""Robô da Arca: busca as partidas competitivas na HenrikDev API e grava em data/partidas.json."""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# Jogadores da Arca. "nome" é como aparece no app; "contas" são os Riot IDs.
# Para mudar um nome ou incluir alguém, edite só esta lista.
# ---------------------------------------------------------------------------
JOGADORES = [
    {"nome": "João", "contas": [("lebr0nj4mesz", "james"), ("Zowick4", "zowk")]},
    {"nome": "Dioninha", "contas": [("Zonik44", "Zok44")]},
    {"nome": "Jamal", "contas": [("JAMAL", "7109")]},
    {"nome": "Penhoto", "contas": [("Penhonho", "1227")]},
    {"nome": "VYN1PK", "contas": [("VYN1PK", "7361")]},
]

REGIAO = "br"
PLATAFORMA = "pc"
MODO = "competitive"
PARTIDAS_POR_CONTA = 5          # a API limita em 10; 5 cobre uma noite de jogo
PAUSA_ENTRE_CONTAS = 15         # segundos, para respeitar o limite da chave Basic
MINIMO_DA_ARCA = 2              # só guarda partidas com pelo menos 2 jogadores da Arca

BASE = "https://api.henrikdev.xyz/valorant/v4/matches"
ARQUIVO = os.path.join(os.path.dirname(__file__), "..", "data", "partidas.json")


def chave_conta(nome, tag):
    return (nome.strip().lower() + "#" + tag.strip().lower())


MAPA_CONTAS = {}
for j in JOGADORES:
    for nome, tag in j["contas"]:
        MAPA_CONTAS[chave_conta(nome, tag)] = j["nome"]


def buscar(nome, tag, api_key):
    url = "%s/%s/%s/%s/%s?mode=%s&size=%d" % (
        BASE, REGIAO, PLATAFORMA,
        urllib.parse.quote(nome, safe=""), urllib.parse.quote(tag, safe=""),
        MODO, PARTIDAS_POR_CONTA,
    )
    for tentativa in range(3):
        req = urllib.request.Request(url, headers={"Authorization": api_key, "User-Agent": "arca-robo"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8")).get("data") or []
        except urllib.error.HTTPError as e:
            corpo = e.read().decode("utf-8", "replace")[:300]
            if e.code == 429 and tentativa < 2:
                espera = int(e.headers.get("Retry-After") or e.headers.get("X-RateLimit-Reset") or 30)
                print("  limite atingido, aguardando %ss" % espera)
                time.sleep(espera + 1)
                continue
            raise RuntimeError("HTTP %s em %s#%s: %s" % (e.code, nome, tag, corpo))
    return []


def resumir(partida):
    meta = partida.get("metadata") or {}
    jogadores = partida.get("players") or []
    times = {t.get("team_id"): t for t in (partida.get("teams") or [])}

    da_arca = {}
    time_arca = None
    for p in jogadores:
        quem = MAPA_CONTAS.get(chave_conta(p.get("name", ""), p.get("tag", "")))
        if not quem:
            continue
        time_arca = time_arca or p.get("team_id")
        s = p.get("stats") or {}
        da_arca[quem] = {
            "conta": "%s#%s" % (p.get("name"), p.get("tag")),
            "agente": (p.get("agent") or {}).get("name"),
            "k": s.get("kills", 0),
            "d": s.get("deaths", 0),
            "a": s.get("assists", 0),
            "score": s.get("score", 0),
            "hs": s.get("headshots", 0),
            "tiros": (s.get("headshots", 0) + s.get("bodyshots", 0) + s.get("legshots", 0)),
            "dano": (s.get("damage") or {}).get("dealt", 0),
        }

    if len(da_arca) < MINIMO_DA_ARCA or not time_arca:
        return None

    nosso = times.get(time_arca) or {}
    r = nosso.get("rounds") or {}
    ganhos, perdidos = r.get("won", 0), r.get("lost", 0)
    rounds = ganhos + perdidos or len(partida.get("rounds") or []) or 1
    for v in da_arca.values():
        v["acs"] = round(v["score"] / rounds)

    if ganhos == perdidos:
        resultado = "E"
    else:
        resultado = "V" if nosso.get("won") else "D"

    return {
        "inicio": meta.get("started_at"),
        "duracao_ms": meta.get("game_length_in_ms"),
        "mapa": (meta.get("map") or {}).get("name"),
        "rounds": rounds,
        "placar": [ganhos, perdidos],
        "resultado": resultado,
        "jogadores": da_arca,
    }


def main():
    api_key = os.environ.get("HENRIK_API_KEY", "").strip()
    if not api_key:
        print("ERRO: secret HENRIK_API_KEY não configurado no repositório.")
        sys.exit(1)

    try:
        with open(ARQUIVO, encoding="utf-8") as f:
            dados = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        dados = {}
    partidas = dados.get("partidas") or {}

    novas, falhas, contas = 0, 0, 0
    for j in JOGADORES:
        for nome, tag in j["contas"]:
            contas += 1
            print("Buscando %s#%s..." % (nome, tag))
            try:
                lista = buscar(nome, tag, api_key)
            except Exception as e:
                falhas += 1
                print("  FALHA: %s" % e)
                time.sleep(PAUSA_ENTRE_CONTAS)
                continue
            for p in lista:
                mid = (p.get("metadata") or {}).get("match_id")
                if not mid:
                    continue
                resumo = resumir(p)
                if resumo is None:
                    continue
                if mid not in partidas:
                    novas += 1
                partidas[mid] = resumo
            print("  %d partidas lidas" % len(lista))
            time.sleep(PAUSA_ENTRE_CONTAS)

    if falhas == contas:
        print("ERRO: nenhuma conta respondeu. Verifique a chave e os Riot IDs.")
        sys.exit(1)

    dados = {
        "atualizado_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "jogadores": [j["nome"] for j in JOGADORES],
        "partidas": dict(sorted(partidas.items(), key=lambda kv: kv[1].get("inicio") or "")),
    }
    os.makedirs(os.path.dirname(ARQUIVO), exist_ok=True)
    with open(ARQUIVO, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    print("Pronto: %d partidas novas, %d no total, %d falhas." % (novas, len(partidas), falhas))


if __name__ == "__main__":
    main()
