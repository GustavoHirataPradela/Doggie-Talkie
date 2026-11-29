import time

TAM_TABULEIRO = 6
NAVIOS_TAMANHOS = [3, 2, 2]
TOTAL_CELULAS_NAVIO = sum(NAVIOS_TAMANHOS)

GAME_MAGIC = 0xAA

OP_CONVITE   = 0x01
OP_ACEITAR   = 0x02
OP_RECUSAR   = 0x03
OP_PRONTO    = 0x04
OP_TIRO      = 0x05
OP_RESULTADO = 0x06
OP_FIM_JOGO  = 0x07
OP_DESISTIR  = 0x08

RES_ERROU           = 0
RES_ACERTOU         = 1
RES_AFUNDOU         = 2
RES_IMPACTO_SOFRIDO = 3

NAVAL_MENU                 = 100
NAVAL_SELECIONAR_OPONENTE  = 101
NAVAL_AGUARDANDO_ACEITE    = 102
NAVAL_RECEBENDO_CONVITE    = 103
NAVAL_POSICIONAR_NAVIOS    = 104
NAVAL_AGUARDANDO_PRONTO    = 105
NAVAL_MEU_TURNO            = 106
NAVAL_AGUARDANDO_RESULTADO = 107
NAVAL_AGUARDANDO_TIRO      = 108
NAVAL_FIM_DE_JOGO          = 109
NAVAL_MOSTRANDO_RESULTADO  = 110

_MENSAGENS_RESULTADO = {
    RES_ERROU:           "Tiro n'agua!",
    RES_ACERTOU:         "Impacto!",
    RES_AFUNDOU:         "Navio afundado!",
    RES_IMPACTO_SOFRIDO: "Impacto recebido!",
}

def novo_estado_jogo():
    return {
        "oponente_id": None,
        "meus_navios": [],
        "acertos_sofridos": 0,
        "tiros_recebidos": [[None] * TAM_TABULEIRO for _ in range(TAM_TABULEIRO)],
        "meus_tiros": [[None] * TAM_TABULEIRO for _ in range(TAM_TABULEIRO)],
        "acertos_causados": 0,
        "ultimo_tiro": (0, 0),
        "ultimo_resultado": None,
        "tempo_inicio_resultado": 0,
        "resultado_proximo_estado": None,
        "pronto_local": False,
        "pronto_remoto": False,
        "navio_atual_idx": 0,
        "posic_cursor_linha": 0,
        "posic_cursor_coluna": 0,
        "orientacao": "H",
        "cursor_linha": 0,
        "cursor_coluna": 0,
        "fase_tiro": 0,
        "vencedor": None,
        "som_fim_tocado": False,
        "msg_status": "",
        "proximo_estado": None,
        "fila_envio": [],
    }

jogo = novo_estado_jogo()

_enviar_com_ack = None
_get_my_id = None
_buzzer = None

def iniciar_modulo(enviar_com_ack_fn, get_my_id_fn, buzzer_pwm=None):
    global _enviar_com_ack, _get_my_id, _buzzer
    _enviar_com_ack = enviar_com_ack_fn
    _get_my_id = get_my_id_fn
    _buzzer = buzzer_pwm

# ------------------------------------------------------------------------
# Efeitos Sonoros (Buzzer PWM)
# ------------------------------------------------------------------------
def _tocar_sequencia(notas):
    if _buzzer is None:
        return
    for freq, duracao_ms, pausa_ms in notas:
        if freq > 0:
            _buzzer.freq(freq)
            _buzzer.duty_u16(30000)
        else:
            _buzzer.duty_u16(0)
        time.sleep_ms(duracao_ms)
        _buzzer.duty_u16(0)
        if pausa_ms > 0:
            time.sleep_ms(pausa_ms)

def som_tiro_agua():
    # Tom descendente grave simbolizando agua ("splash")
    _tocar_sequencia([(380, 70, 15), (240, 110, 0)])

def som_impacto():
    # Explosao dupla aguda e energica
    _tocar_sequencia([(750, 60, 25), (1050, 110, 0)])

def som_impacto_sofrido():
    # Alerta grave de dano recebido
    _tocar_sequencia([(220, 90, 30), (165, 130, 0)])

def som_navio_afundado():
    # Queda dramatica em 4 estagios
    _tocar_sequencia([(600, 70, 20), (450, 70, 20), (320, 80, 20), (180, 180, 0)])

def som_vitoria():
    # Fanfarra ascendente (Do - Mi - Sol - Do agudo)
    _tocar_sequencia([(523, 90, 20), (659, 90, 20), (784, 90, 20), (1047, 250, 0)])

def som_derrota():
    # Marcha descendente triste
    _tocar_sequencia([(392, 130, 25), (370, 130, 25), (349, 130, 25), (330, 280, 0)])

# ------------------------------------------------------------------------
# Rede e Helpers
# ------------------------------------------------------------------------
def _payload(opcode, a=0, b=0, c=0):
    return bytes([GAME_MAGIC, opcode, a & 0xFF, b & 0xFF, c & 0xFF])

def eh_pacote_de_jogo(payload):
    return len(payload) >= 2 and payload[0] == GAME_MAGIC

def _enviar(opcode, a=0, b=0, c=0):
    return _enviar_com_ack(jogo["oponente_id"], _payload(opcode, a, b, c))

def _agendar_envio(dest_id, opcode, a=0, b=0, c=0):
    jogo["fila_envio"].append((dest_id, _payload(opcode, a, b, c)))

def processar_fila_envio():
    while jogo["fila_envio"]:
        dest_id, pkt = jogo["fila_envio"].pop(0)
        time.sleep_ms(40)
        _enviar_com_ack(dest_id, pkt)

def _navio_na_celula(linha, coluna):
    for navio in jogo["meus_navios"]:
        if (linha, coluna) in navio["celulas"]:
            return navio
    return None

def _celulas_candidatas(linha, coluna, tamanho, orientacao):
    celulas = []
    for i in range(tamanho):
        l = linha + (i if orientacao == "V" else 0)
        c = coluna + (i if orientacao == "H" else 0)
        celulas.append((l, c))
    return celulas

def _ha_sobreposicao(celulas):
    ocupadas = set()
    for navio in jogo["meus_navios"]:
        ocupadas.update(navio["celulas"])
    return any(cel in ocupadas for cel in celulas)

def _clamp_posicionamento():
    idx = jogo["navio_atual_idx"]
    if idx >= len(NAVIOS_TAMANHOS):
        return
    tamanho = NAVIOS_TAMANHOS[idx]
    if jogo["orientacao"] == "H":
        max_linha = TAM_TABULEIRO - 1
        max_coluna = TAM_TABULEIRO - tamanho
    else:
        max_linha = TAM_TABULEIRO - tamanho
        max_coluna = TAM_TABULEIRO - 1
    jogo["posic_cursor_linha"] = max(0, min(max_linha, jogo["posic_cursor_linha"]))
    jogo["posic_cursor_coluna"] = max(0, min(max_coluna, jogo["posic_cursor_coluna"]))

def iniciar_convite(oponente_id):
    jogo["oponente_id"] = oponente_id
    return _enviar(OP_CONVITE)

def responder_convite(aceitar):
    _enviar(OP_ACEITAR if aceitar else OP_RECUSAR)

def marcar_pronto():
    jogo["pronto_local"] = True
    _enviar(OP_PRONTO)

def atirar(linha, coluna):
    jogo["ultimo_tiro"] = (linha, coluna)
    _enviar(OP_TIRO, linha, coluna)

def desistir():
    _enviar(OP_DESISTIR)

def processar_pacote_naval(src_id, payload):
    if not eh_pacote_de_jogo(payload):
        return False

    opcode = payload[1]
    a = payload[2] if len(payload) > 2 else 0
    b = payload[3] if len(payload) > 3 else 0
    c = payload[4] if len(payload) > 4 else 0

    if opcode == OP_CONVITE:
        jogo.clear()
        jogo.update(novo_estado_jogo())
        jogo["oponente_id"] = src_id
        jogo["proximo_estado"] = NAVAL_RECEBENDO_CONVITE

    elif opcode == OP_ACEITAR:
        if jogo["oponente_id"] == src_id:
            jogo["proximo_estado"] = NAVAL_POSICIONAR_NAVIOS

    elif opcode == OP_RECUSAR:
        if jogo["oponente_id"] == src_id:
            jogo["msg_status"] = "Convite recusado"
            jogo["proximo_estado"] = NAVAL_MENU

    elif opcode == OP_PRONTO:
        if jogo["oponente_id"] == src_id:
            jogo["pronto_remoto"] = True
            if jogo["pronto_local"]:
                _comecar_batalha()

    elif opcode == OP_TIRO:
        if jogo["oponente_id"] == src_id:
            _tratar_tiro_recebido(src_id, a, b)

    elif opcode == OP_RESULTADO:
        if jogo["oponente_id"] == src_id:
            _tratar_resultado_recebido(a, b, c)

    elif opcode == OP_FIM_JOGO:
        if jogo["oponente_id"] == src_id:
            jogo["vencedor"] = a
            jogo["proximo_estado"] = NAVAL_FIM_DE_JOGO

    elif opcode == OP_DESISTIR:
        if jogo["oponente_id"] == src_id:
            jogo["vencedor"] = _get_my_id()
            jogo["proximo_estado"] = NAVAL_FIM_DE_JOGO

    return True

def _comecar_batalha():
    meu_id = _get_my_id()
    if meu_id < jogo["oponente_id"]:
        jogo["proximo_estado"] = NAVAL_MEU_TURNO
    else:
        jogo["proximo_estado"] = NAVAL_AGUARDANDO_TIRO

def _tratar_tiro_recebido(src_id, linha, coluna):
    navio = _navio_na_celula(linha, coluna)
    jogo["tiros_recebidos"][linha][coluna] = (navio is not None)

    if navio is None:
        som_tiro_agua()
        _agendar_envio(src_id, OP_RESULTADO, linha, coluna, RES_ERROU)
        jogo["proximo_estado"] = NAVAL_MEU_TURNO
        return

    navio.setdefault("atingidas", set())
    if (linha, coluna) not in navio["atingidas"]:
        navio["atingidas"].add((linha, coluna))
        jogo["acertos_sofridos"] += 1

    afundou = len(navio["atingidas"]) == len(navio["celulas"])
    if afundou:
        navio["afundado"] = True
        som_navio_afundado()
    else:
        som_impacto_sofrido()

    resultado = RES_AFUNDOU if afundou else RES_ACERTOU
    _agendar_envio(src_id, OP_RESULTADO, linha, coluna, resultado)

    # Mostra "Navio afundado!" ou "Impacto recebido!" por 1s antes de jogar ou encerrar
    jogo["ultimo_resultado"] = RES_AFUNDOU if afundou else RES_IMPACTO_SOFRIDO
    jogo["tempo_inicio_resultado"] = time.ticks_ms()

    if jogo["acertos_sofridos"] >= TOTAL_CELULAS_NAVIO:
        _agendar_envio(src_id, OP_FIM_JOGO, src_id)
        jogo["vencedor"] = src_id
        jogo["resultado_proximo_estado"] = NAVAL_FIM_DE_JOGO
    else:
        jogo["resultado_proximo_estado"] = NAVAL_MEU_TURNO

    jogo["proximo_estado"] = NAVAL_MOSTRANDO_RESULTADO

def _tratar_resultado_recebido(linha, coluna, resultado):
    if jogo["meus_tiros"][linha][coluna] is None:
        jogo["meus_tiros"][linha][coluna] = (resultado != RES_ERROU)
        if resultado != RES_ERROU:
            jogo["acertos_causados"] += 1

    if resultado == RES_ERROU:
        som_tiro_agua()
    elif resultado == RES_ACERTOU:
        som_impacto()
    elif resultado == RES_AFUNDOU:
        som_navio_afundado()

    jogo["ultimo_resultado"] = resultado
    jogo["tempo_inicio_resultado"] = time.ticks_ms()

    if jogo["acertos_causados"] >= TOTAL_CELULAS_NAVIO:
        jogo["vencedor"] = _get_my_id()
        jogo["resultado_proximo_estado"] = NAVAL_FIM_DE_JOGO
    else:
        jogo["resultado_proximo_estado"] = NAVAL_AGUARDANDO_TIRO

    jogo["proximo_estado"] = NAVAL_MOSTRANDO_RESULTADO

# ------------------------------------------------------------------------
# Desenho do Tabuleiro
# ------------------------------------------------------------------------
_ORIGEM_X = 22
_ORIGEM_Y = 20
_CELULA = 14

def _desenhar_grid(oled):
    tam_total = TAM_TABULEIRO * _CELULA
    for i in range(TAM_TABULEIRO + 1):
        oled.vline(_ORIGEM_X + i * _CELULA, _ORIGEM_Y, tam_total, 1)
        oled.hline(_ORIGEM_X, _ORIGEM_Y + i * _CELULA, tam_total, 1)

def _marcar_celula(oled, linha, coluna, caractere):
    x = _ORIGEM_X + coluna * _CELULA + 3
    y = _ORIGEM_Y + linha * _CELULA + 3
    oled.text(caractere, x, y)

def _destacar_cursor(oled, linha, coluna):
    x = _ORIGEM_X + coluna * _CELULA
    y = _ORIGEM_Y + linha * _CELULA
    oled.rect(x + 1, y + 1, _CELULA - 2, _CELULA - 2, 1)

def _destacar_linha(oled, linha):
    y = _ORIGEM_Y + linha * _CELULA
    oled.text(">", _ORIGEM_X - 10, y + 3)
    oled.text("<", _ORIGEM_X + TAM_TABULEIRO * _CELULA + 2, y + 3)

def desenhar_tabuleiro_proprio(oled, cursor=None):
    _desenhar_grid(oled)
    for navio in jogo["meus_navios"]:
        atingidas = navio.get("atingidas", set())
        for (l, c) in navio["celulas"]:
            _marcar_celula(oled, l, c, "X" if (l, c) in atingidas else "#")
    for l in range(TAM_TABULEIRO):
        for c in range(TAM_TABULEIRO):
            if jogo["tiros_recebidos"][l][c] is False:
                _marcar_celula(oled, l, c, "o")
    if cursor:
        _destacar_cursor(oled, *cursor)

def desenhar_tabuleiro_ataque(oled, cursor=None):
    _desenhar_grid(oled)
    for l in range(TAM_TABULEIRO):
        for c in range(TAM_TABULEIRO):
            v = jogo["meus_tiros"][l][c]
            if v is True:
                _marcar_celula(oled, l, c, "X")
            elif v is False:
                _marcar_celula(oled, l, c, "o")
    if cursor:
        _destacar_cursor(oled, *cursor)

# ------------------------------------------------------------------------
# Telas
# ------------------------------------------------------------------------
def tela_naval_menu(oled, nav, clique_a, clique_b, estado_atual_fallback):
    oled.text("=== BATALHA NAVAL ===", 0, 10)
    oled.text("[A] Desafiar no", 0, 50)
    oled.text("[B] Voltar", 0, 70)
    if jogo["msg_status"]:
        oled.text(jogo["msg_status"], 0, 105)

    if clique_a:
        jogo.clear()
        jogo.update(novo_estado_jogo())
        return NAVAL_SELECIONAR_OPONENTE
    if clique_b:
        jogo["msg_status"] = ""
        return estado_atual_fallback
    return None

def tela_selecionar_oponente(oled, nav_x, clique_a, clique_b):
    if nav_x != 0:
        novo = jogo["oponente_id"] or 2
        novo = max(1, min(254, novo + nav_x))
        jogo["oponente_id"] = novo
    if jogo["oponente_id"] is None:
        jogo["oponente_id"] = 2

    oled.text("Desafiar quem?", 0, 10)
    oled.text("< No {} >".format(jogo["oponente_id"]), 10, 50)
    oled.text("[A] Convidar", 0, 90)
    oled.text("[B] Cancelar", 0, 108)

    if clique_a:
        oled.fill(0)
        oled.text("Convidando...", 10, 56)
        oled.show()
        if iniciar_convite(jogo["oponente_id"]):
            return NAVAL_AGUARDANDO_ACEITE
        else:
            jogo["msg_status"] = "Sem resposta"
            return NAVAL_MENU
    if clique_b:
        return NAVAL_MENU
    return None

def tela_aguardando_aceite(oled, nav, clique_a, clique_b):
    oled.text("Aguardando", 0, 35)
    oled.text("No {} aceitar...".format(jogo["oponente_id"]), 0, 50)
    oled.text("[B] Cancelar", 0, 108)
    if clique_b:
        desistir()
        return NAVAL_MENU
    return None

def tela_recebendo_convite(oled, nav, clique_a, clique_b):
    oled.text("Convite recebido!", 0, 10)
    oled.text("No {} quer".format(jogo["oponente_id"]), 0, 35)
    oled.text("jogar com voce.", 0, 48)
    oled.text("[A] Aceitar", 0, 90)
    oled.text("[B] Recusar", 0, 108)
    if clique_a:
        responder_convite(True)
        return NAVAL_POSICIONAR_NAVIOS
    if clique_b:
        responder_convite(False)
        return NAVAL_MENU
    return None

def tela_posicionar_navios(oled, nav, nav_x, clique_a, clique_b, clique_c):
    idx = jogo["navio_atual_idx"]
    if idx >= len(NAVIOS_TAMANHOS):
        marcar_pronto()
        return NAVAL_AGUARDANDO_PRONTO

    tamanho = NAVIOS_TAMANHOS[idx]

    if nav != 0:
        jogo["posic_cursor_linha"] += nav
    if nav_x != 0:
        jogo["posic_cursor_coluna"] += nav_x
    if clique_c:
        jogo["orientacao"] = "V" if jogo["orientacao"] == "H" else "H"
    _clamp_posicionamento()

    linha, coluna = jogo["posic_cursor_linha"], jogo["posic_cursor_coluna"]
    celulas = _celulas_candidatas(linha, coluna, tamanho, jogo["orientacao"])
    invalido = _ha_sobreposicao(celulas)

    oled.text("Navio {}/{} T{}".format(idx + 1, len(NAVIOS_TAMANHOS), tamanho), 0, 0)

    _desenhar_grid(oled)
    for navio in jogo["meus_navios"]:
        for (l, c) in navio["celulas"]:
            _marcar_celula(oled, l, c, "#")

    marca = "x" if invalido else "+"
    for (l, c) in celulas:
        _marcar_celula(oled, l, c, marca)

    if invalido:
        oled.text("Sobreposto!", 0, 116)
    else:
        oled.text("[A]OK [B]Volta", 0, 116)
    oled.text("Girar: [C] ({})".format(jogo["orientacao"]), 0, 106)

    if clique_a and not invalido:
        jogo["meus_navios"].append({
            "celulas": celulas,
            "afundado": False,
            "orientacao": jogo["orientacao"],
        })
        jogo["navio_atual_idx"] += 1
        jogo["posic_cursor_linha"] = 0
        jogo["posic_cursor_coluna"] = 0
        jogo["orientacao"] = "H"
        _clamp_posicionamento()
    elif clique_b:
        if jogo["meus_navios"]:
            navio_removido = jogo["meus_navios"].pop()
            jogo["navio_atual_idx"] -= 1
            jogo["posic_cursor_linha"], jogo["posic_cursor_coluna"] = navio_removido["celulas"][0]
            jogo["orientacao"] = navio_removido["orientacao"]
        else:
            desistir()
            return NAVAL_MENU

    return None

def tela_aguardando_pronto(oled, nav, clique_a, clique_b):
    oled.text("Aguardando o", 0, 40)
    oled.text("oponente ficar", 0, 52)
    oled.text("pronto...", 0, 64)
    oled.text("[B] Desistir", 0, 108)
    if jogo["pronto_remoto"] and jogo["pronto_local"]:
        _comecar_batalha()
    if clique_b:
        desistir()
        return NAVAL_MENU
    return None

def tela_meu_turno(oled, nav, nav_x, clique_a, clique_b):
    oled.text("SEU TURNO - Atirar", 0, 5)
    fase = jogo["fase_tiro"]

    if fase == 0:
        if nav != 0:
            jogo["cursor_linha"] = max(0, min(TAM_TABULEIRO - 1, jogo["cursor_linha"] + nav))

        desenhar_tabuleiro_ataque(oled, cursor=None)
        _destacar_linha(oled, jogo["cursor_linha"])

        oled.text("Linha: [A] ok", 0, 118)
        if clique_a:
            jogo["fase_tiro"] = 1
        elif clique_b:
            desistir()
            return NAVAL_MENU

    else:
        if nav_x != 0:
            jogo["cursor_coluna"] = max(0, min(TAM_TABULEIRO - 1, jogo["cursor_coluna"] + nav_x))
        linha, coluna = jogo["cursor_linha"], jogo["cursor_coluna"]

        desenhar_tabuleiro_ataque(oled, cursor=(linha, coluna))

        ja_tentado = jogo["meus_tiros"][linha][coluna] is not None
        if ja_tentado:
            oled.text("Ja tentou aqui!", 0, 118)
        else:
            oled.text("Coluna: [A] Atirar!", 0, 118)

        if clique_a and not ja_tentado:
            atirar(linha, coluna)
            jogo["fase_tiro"] = 0
            return NAVAL_AGUARDANDO_RESULTADO
        elif clique_b:
            jogo["fase_tiro"] = 0

    return None

def tela_aguardando_resultado(oled, nav, clique_a, clique_b):
    oled.text("Aguardando", 20, 40)
    oled.text("resultado...", 16, 54)
    oled.text("[A] Reenviar tiro", 0, 95)
    oled.text("[B] Desistir", 0, 110)
    if clique_a:
        l, c = jogo["ultimo_tiro"]
        atirar(l, c)
    elif clique_b:
        desistir()
        return NAVAL_MENU
    return None

def tela_mostrando_resultado(oled, nav, clique_a, clique_b):
    resultado = jogo["ultimo_resultado"]
    mensagem = _MENSAGENS_RESULTADO.get(resultado, "...")

    x = max(0, (128 - len(mensagem) * 8) // 2)
    oled.text(mensagem, x, 58)

    if time.ticks_diff(time.ticks_ms(), jogo["tempo_inicio_resultado"]) >= 1000:
        proximo = jogo["resultado_proximo_estado"] or NAVAL_AGUARDANDO_TIRO
        jogo["resultado_proximo_estado"] = None
        return proximo

    return None

def tela_aguardando_tiro(oled, nav, clique_a, clique_b):
    oled.text("Vez do oponente", 4, 5)
    desenhar_tabuleiro_proprio(oled)
    oled.text("[B] Desistir", 0, 118)
    if clique_b:
        desistir()
        return NAVAL_MENU
    return None

def tela_fim_de_jogo(oled, nav, clique_a, clique_b, estado_atual_fallback):
    venci = jogo["vencedor"] == _get_my_id()

    if not jogo["som_fim_tocado"]:
        jogo["som_fim_tocado"] = True
        if venci:
            som_vitoria()
        else:
            som_derrota()

    if venci:
        oled.text("=== VITORIA! ===", 4, 40)
    else:
        oled.text("=== DERROTA ===", 6, 40)
    oled.text("[A/B] Menu", 20, 90)
    if clique_a or clique_b:
        return estado_atual_fallback
    return None

def renderizar_tela(estado, oled, nav, nav_x, clique_a, clique_b, clique_c, estado_menu_principal):
    processar_fila_envio()

    if estado == NAVAL_MENU:
        return tela_naval_menu(oled, nav, clique_a, clique_b, estado_menu_principal)
    if estado == NAVAL_SELECIONAR_OPONENTE:
        return tela_selecionar_oponente(oled, nav_x, clique_a, clique_b)
    if estado == NAVAL_AGUARDANDO_ACEITE:
        return tela_aguardando_aceite(oled, nav, clique_a, clique_b)
    if estado == NAVAL_RECEBENDO_CONVITE:
        return tela_recebendo_convite(oled, nav, clique_a, clique_b)
    if estado == NAVAL_POSICIONAR_NAVIOS:
        return tela_posicionar_navios(oled, nav, nav_x, clique_a, clique_b, clique_c)
    if estado == NAVAL_AGUARDANDO_PRONTO:
        return tela_aguardando_pronto(oled, nav, clique_a, clique_b)
    if estado == NAVAL_MEU_TURNO:
        return tela_meu_turno(oled, nav, nav_x, clique_a, clique_b)
    if estado == NAVAL_AGUARDANDO_RESULTADO:
        return tela_aguardando_resultado(oled, nav, clique_a, clique_b)
    if estado == NAVAL_MOSTRANDO_RESULTADO:
        return tela_mostrando_resultado(oled, nav, clique_a, clique_b)
    if estado == NAVAL_AGUARDANDO_TIRO:
        return tela_aguardando_tiro(oled, nav, clique_a, clique_b)
    if estado == NAVAL_FIM_DE_JOGO:
        return tela_fim_de_jogo(oled, nav, clique_a, clique_b, estado_menu_principal)
    return None