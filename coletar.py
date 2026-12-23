"""Coleta os números públicos dos dois canais e grava dados.js para o painel.

Só lê páginas públicas do YouTube, sem login e sem chave.
Uso: python coletar.py
"""
import csv
import json
import re
import sys
import time
import urllib.request
from xml.etree import ElementTree
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

PASTA = Path(__file__).resolve().parent
HISTORICO = PASTA / "historico.json"
SAIDA = PASTA / "dados.js"
COLETAS_ANTIGAS = PASTA.parent / "canal-dark" / "planilha" / "coletas"

CANAIS = [
    {"chave": "conta", "nome": "Faça a Conta", "arroba": "facaacontabr",
     "id": "UCpNaXsJJYKiZTGDzUVFuEGA"},
    {"chave": "historias", "nome": "E se fosse de verdade?", "arroba": "esefossedeverdade",
     "id": "UCnJwSnu0Z5FAGHIqZFcyrDQ"},
]

CABECALHOS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "Chrome/131 Safari/537.36",
    "Accept-Language": "pt-BR,pt;q=0.9",
    "Cookie": "SOCS=CAI",
}


def baixar(url, corpo=None):
    cabecalhos = dict(CABECALHOS)
    if corpo is not None:
        corpo = json.dumps(corpo).encode()
        cabecalhos["Content-Type"] = "application/json"
    pedido = urllib.request.Request(url, data=corpo, headers=cabecalhos)
    with urllib.request.urlopen(pedido, timeout=30) as resposta:
        return resposta.read().decode("utf-8", "replace")


def objeto_js(html, nome):
    achou = re.search(nome + r"\s*=\s*(?=\{)", html)
    if not achou:
        raise ValueError(f"{nome} não apareceu na página")
    return json.JSONDecoder().raw_decode(html, achou.end())[0]


def percorrer(no):
    """Todos os dicionários de uma árvore JSON."""
    pilha = [no]
    while pilha:
        atual = pilha.pop()
        if isinstance(atual, dict):
            yield atual
            pilha.extend(atual.values())
        elif isinstance(atual, list):
            pilha.extend(atual)


def numero(texto):
    """'1.712 visualizações' -> 1712, '1,2 mil inscritos' -> 1200."""
    achou = re.search(r"([\d.,]+)\s*(mil|mi)?", texto)
    if not achou:
        return None
    valor = float(achou.group(1).replace(".", "").replace(",", "."))
    return round(valor * {"mil": 1_000, "mi": 1_000_000, None: 1}[achou.group(2)])


def ler_item(item, listagem):
    """Título e contagem que a própria lista do canal mostra (arredondada acima de mil)."""
    video = re.search(r'"videoId": "([\w-]{11})"', json.dumps(item))
    meta = item.get("overlayMetadata", {})
    titulo = meta.get("primaryText", {}).get("content")
    linha = json.dumps(meta.get("secondRow", meta.get("secondaryText", {})), ensure_ascii=False)
    views = re.search(r'([\d.,]+(?:\s*mil|\s*mi)?)\s*visualizaç', linha.replace("\xa0", " "))
    if video and titulo and views:
        listagem[video.group(1)] = {"titulo": titulo, "views": numero(views.group(1))}


def ler_feed(canal):
    """Feed público dos 15 vídeos mais novos; responde mesmo onde a página do vídeo não abre."""
    atomo = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
             "m": "http://search.yahoo.com/mrss/"}
    try:
        raiz = ElementTree.fromstring(baixar(
            f"https://www.youtube.com/feeds/videos.xml?channel_id={canal['id']}"))
        feed = {}
        for item in raiz.findall("a:entry", atomo):
            estatisticas = item.find("m:group/m:community/m:statistics", atomo)
            curtidas = item.find("m:group/m:community/m:starRating", atomo)
            feed[item.findtext("yt:videoId", namespaces=atomo)] = {
                "titulo": item.findtext("a:title", namespaces=atomo),
                "publicado": item.findtext("a:published", namespaces=atomo),
                "views": int(estatisticas.get("views")),
                "likes": int(curtidas.get("count")) if curtidas is not None else None,
            }
        return feed
    except Exception as erro:
        print(f"  aviso: feed de {canal['nome']} não lido ({type(erro).__name__}: {erro})")
        return {}


def montar_reserva(video_id, canal, anterior, feed, listagem):
    """Vídeo montado pelo feed e pela lista, quando a página dele não abre."""
    fontes = [f for f in (feed.get(video_id), listagem.get(video_id)) if f]
    if not fontes:
        return None
    video = {"id": video_id, "canal": canal["id"], "likes": None, "publicado": None, **anterior}
    for fonte in reversed(fontes):  # o feed vale mais que a lista
        video.update({k: v for k, v in fonte.items() if k != "views" and v is not None
                      and not (k == "publicado" and anterior.get("publicado"))})
    # As fontes de reserva atrasam e arredondam: a contagem não volta para trás por causa delas.
    video["views"] = max([anterior.get("views", 0)] + [f["views"] for f in fontes])
    return video


def ler_canal(canal):
    """Inscritos e ids dos vídeos públicos."""
    inscritos, ids, listagem = None, set(), {}
    for aba in ("shorts", "videos"):
        html = baixar(f"https://www.youtube.com/@{canal['arroba']}/{aba}")
        dados = objeto_js(html, "ytInitialData")
        chave_api = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', html)
        versao = re.search(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"', html)

        for no in percorrer(dados):
            for valor in no.values():
                if not isinstance(valor, str):
                    continue
                if inscritos is None and re.match(r"[\d.,]+\s*(mil |mi )?(de )?inscritos?\b", valor):
                    inscritos = numero(valor)

        pagina, continuacoes = dados.get("contents", {}), 0
        while pagina:
            proxima = None
            for no in percorrer(pagina):
                video = no.get("videoId")
                if isinstance(video, str) and len(video) == 11:
                    ids.add(video)
                if "shortsLockupViewModel" in no:
                    ler_item(no["shortsLockupViewModel"], listagem)
                if "continuationCommand" in no and "token" in no["continuationCommand"]:
                    proxima = no["continuationCommand"]["token"]
            if not (proxima and chave_api and versao) or continuacoes >= 50:
                break
            continuacoes += 1
            pagina = json.loads(baixar(
                f"https://www.youtube.com/youtubei/v1/browse?key={chave_api.group(1)}",
                {"context": {"client": {"clientName": "WEB", "clientVersion": versao.group(1),
                                        "hl": "pt", "gl": "BR"}},
                 "continuation": proxima}))
    return inscritos, ids, listagem


def ler_video(video_id, tentativas=2):
    """Devolve (id, dados) ou (id, None) se a página não respondeu como esperado.

    O YouTube às vezes manda uma página sem a contagem; uma nova tentativa resolve.
    """
    for tentativa in range(1, tentativas + 1):
        try:
            html = baixar(f"https://www.youtube.com/watch?v={video_id}")
            resposta = objeto_js(html, "ytInitialPlayerResponse")
            detalhes = resposta["videoDetails"]
            micro = resposta.get("microformat", {}).get("playerMicroformatRenderer", {})
            likes = micro.get("likeCount")
            return video_id, {
                "id": video_id,
                "canal": detalhes["channelId"],
                "titulo": detalhes["title"],
                "views": int(detalhes["viewCount"]),
                "likes": int(likes) if likes is not None else None,
                "segundos": int(detalhes.get("lengthSeconds", 0)),
                "publicado": micro.get("publishDate"),
            }
        except Exception as erro:  # um vídeo com falha não derruba a coleta
            if tentativa == tentativas:
                print(f"  aviso: vídeo {video_id} não lido ({type(erro).__name__}: {erro})")
            else:
                time.sleep(2 * tentativa)
    return video_id, None


def coletas_antigas():
    """Views por vídeo das coletas anteriores ao painel: {id: [[quando, views]]}."""
    pontos = {}
    for arquivo in sorted(COLETAS_ANTIGAS.glob("*.csv")):
        with arquivo.open(encoding="utf-8-sig", newline="") as f:
            for linha in csv.DictReader(f, delimiter=";"):
                try:
                    quando = datetime.strptime(linha["coletado_em"], "%d/%m/%Y %H:%M")
                    views = int(linha["views"])
                except (KeyError, TypeError, ValueError):
                    continue
                pontos.setdefault(linha["id_youtube"], []).append(
                    [quando.isoformat(timespec="minutes"), views])
    return pontos


def precisa_reler(video, agora):
    """Vídeo novo é lido em toda coleta; com mais de 3 dias, a cada 6 horas."""
    if not video or not video.get("publicado") or not video.get("pontos"):
        return True
    hoje = datetime.fromisoformat(agora)
    publicado = datetime.fromisoformat(video["publicado"]).replace(tzinfo=None)
    ultimo = datetime.fromisoformat(video["pontos"][-1][0])
    return hoje - publicado < timedelta(days=3) or hoje - ultimo >= timedelta(hours=6)


def enxugar(itens, quando, agora):
    """Guarda tudo das últimas 48 h e, antes disso, o primeiro ponto e o último de cada dia."""
    corte = (datetime.fromisoformat(agora) - timedelta(hours=48)).isoformat(timespec="minutes")
    por_dia = {quando(i)[:10]: quando(i) for i in itens if quando(i) < corte}
    return [i for n, i in enumerate(itens)
            if n == 0 or quando(i) >= corte or por_dia[quando(i)[:10]] == quando(i)]


def gravar(caminho, texto):
    temporario = caminho.with_suffix(caminho.suffix + ".tmp")
    temporario.write_text(texto, encoding="utf-8")
    temporario.replace(caminho)


def main():
    if sys.stdout is None:  # rodando pela tarefa agendada, sem janela
        sys.stdout = sys.stderr = (PASTA / "coleta.log").open("w", encoding="utf-8")
    # Um histórico ilegível interrompe aqui: melhor do que sobrescrever o passado.
    historico = json.loads(HISTORICO.read_text(encoding="utf-8")) if HISTORICO.exists() \
        else {"coletas": [], "videos": {}}
    agora = datetime.now().isoformat(timespec="minutes")
    coleta = {"quando": agora, "canais": {}}
    erros = []

    for canal in CANAIS:
        print(f"Lendo {canal['nome']}...")
        try:
            inscritos, ids, listagem = ler_canal(canal)
        except Exception as erro:
            erros.append(f"{canal['nome']}: não consegui ler o canal ({erro}). "
                         "Os números mostrados são da última coleta que deu certo.")
            continue
        feed = ler_feed(canal)
        ids |= set(feed)
        conhecidos = {i for i, v in historico["videos"].items() if v["canal"] == canal["id"]}
        todos = sorted(i for i in ids | conhecidos
                       if precisa_reler(historico["videos"].get(i), agora))
        with ThreadPoolExecutor(max_workers=6) as fila:
            lidos = dict(fila.map(ler_video, todos))

        nao_lidos = []
        for video_id, video in lidos.items():
            anterior = historico["videos"].get(video_id, {})
            if video is None:
                video = montar_reserva(video_id, canal, anterior, feed, listagem)
            if video is None:
                nao_lidos.append(video_id)
                continue
            if video["canal"] != canal["id"]:
                continue
            video["pontos"] = enxugar(anterior.get("pontos", []) + [[agora, video["views"]]],
                                      lambda p: p[0], agora)
            historico["videos"][video_id] = video

        do_canal = [v for v in historico["videos"].values() if v["canal"] == canal["id"]]
        if nao_lidos:
            erros.append(f"{canal['nome']}: {len(nao_lidos)} vídeo(s) não responderam nesta coleta.")
        if not do_canal and nao_lidos:
            continue
        coleta["canais"][canal["chave"]] = {
            "inscritos": inscritos,
            "views": sum(v["views"] for v in do_canal),
            "videos": len(do_canal),
        }
        print(f"  {inscritos} inscritos, {len(do_canal)} vídeos públicos")

    if not coleta["canais"]:
        for erro in erros:
            print(erro)
        sys.exit("Nada foi coletado; o painel ficou como estava.")

    historico["coletas"] = enxugar(historico["coletas"] + [coleta], lambda c: c["quando"], agora)
    gravar(HISTORICO, json.dumps(historico, ensure_ascii=False, indent=1))

    antigos = coletas_antigas()
    videos = []
    for video in historico["videos"].values():
        videos.append(dict(video, pontos=sorted(antigos.get(video["id"], []) + video["pontos"])))
    pacote = {"atualizado": agora, "canais": CANAIS, "coletas": historico["coletas"],
              "videos": videos, "erros": erros}
    texto = json.dumps(pacote, ensure_ascii=False).replace("<", "\\u003c")
    gravar(SAIDA, f"window.DADOS = {texto};\n")
    for erro in erros:
        print("Atenção:", erro)
    print("Painel atualizado.")


if __name__ == "__main__":
    main()
