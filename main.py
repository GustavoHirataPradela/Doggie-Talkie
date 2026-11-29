from machine import Pin, SPI, I2C, ADC, PWM

import sh1107

import time

import batalha_naval
import gc
gc.collect()
# ==============================================================================

# 1. CONFIGURAÇÃO DE HARDWARE (BitDogLab V7 & CC1101)

# ==============================================================================



# --- Display OLED 128x128 (SH1107 em I2C1: GP2=SDA, GP3=SCL) ---

i2c = I2C(1, sda=Pin(2), scl=Pin(3), freq=400000)

oled = sh1107.SH1107_I2C(128, 128, i2c)



# --- Controles ---

btn_a = Pin(5, Pin.IN, Pin.PULL_UP)  # Confirmar 🟢

btn_b = Pin(6, Pin.IN, Pin.PULL_UP)  # Voltar / Cancelar / Parada Emergência 🔴

btn_c = Pin(10, Pin.IN, Pin.PULL_UP) # Botão do próprio joystick (SW) - usado p/ girar navio 🔄

joy_y = ADC(Pin(26))                 # Joystick Y (GPIO 26 - Eixo Vertical) 🕹️

joy_x = ADC(Pin(27))                 # Joystick X (GPIO 27 - Eixo Horizontal) 🕹️

buzzer = PWM(Pin(21))                # Buzzer 🔔

buzzer.duty_u16(0)



# --- CC1101 (SPI0) ---

CS_PIN = 17

GDO0_PIN = 20



cs = Pin(CS_PIN, Pin.OUT)

cs.value(1)

pino_gdo0 = Pin(GDO0_PIN, Pin.IN)



spi = SPI(0, baudrate=100000, polarity=0, phase=0,

          sck=Pin(18), mosi=Pin(19), miso=Pin(16))



# ==============================================================================

# 2. VARIÁVEIS GLOBAIS E ESTADOS DO SISTEMA

# ==============================================================================



MY_ID = 1                       # Identificador deste nó na rede 🆔

pacote_recebido = False         # Flag acionada pela interrupção GDO0 🚩

ultimos_seq = {}                # Histórico de sequências por emissor

mensagens_recebidas = []        # Histórico de mensagens válidas 📥

seq_transmissao = 0             # Sequência local de envio (0-15)



# Frases Pré-prontas 💬

FRASES = [

    "1. Ola, tudo bem?",

    "2. Preciso de ajuda!",

    "3. Mensagem recebida",

    "4. Sinal OK",

    "5. Estou a caminho",

    "6. Cheguei ao local",

    "7. Preciso de reforco",

    "8. Situacao sob controle",

    "9. Aguardando instrucoes",

    "10. Operacao concluida"

]



# Estados da Máquina de Interface 🔄

ESTADO_DEFINIR_ID = 0

ESTADO_MENU_PRINCIPAL = 1

ESTADO_SELECIONAR_FRASE = 2

ESTADO_CONFIRMAR_FRASE = 3

ESTADO_SELECIONAR_DESTINO = 4

ESTADO_CONFIRMAR_ENVIO = 5

ESTADO_RESULTADO_ENVIO = 6

ESTADO_MENSAGENS_RECEBIDAS = 7

ESTADO_JAMMING = 8



estado_atual = ESTADO_DEFINIR_ID



# Seletores e Controle de Envio

sel_id_temp = 1

sel_menu = 0

sel_frase = 0

sel_destino = 2

sel_tempo_jam = 5               # Tempo padrão inicial (5 segundos)

ultimo_envio_sucesso = False



# Controle de Borda dos Botões e Joystick

joy_liberado = True

joy_x_liberado = True

btn_a_liberado = True

btn_b_liberado = True

btn_c_liberado = True



# ==============================================================================

# 3. FUNÇÕES AUXILIARES DE FORMATAÇÃO DE TEXTO

# ==============================================================================



def quebrar_texto(texto, max_chars=16):

    palavras = texto.split(' ')

    linhas = []

    linha_atual = ""

    

    for palavra in palavras:

        test_linha = (linha_atual + " " + palavra) if linha_atual else palavra

        if len(test_linha) <= max_chars:

            linha_atual = test_linha

        else:

            if linha_atual:

                linhas.append(linha_atual)

            while len(palavra) > max_chars:

                linhas.append(palavra[:max_chars])

                palavra = palavra[max_chars:]

            linha_atual = palavra

            

    if linha_atual:

        linhas.append(linha_atual)

    return linhas



def desenhar_texto_multilinhas(texto, x, y, max_chars=16, espacamento_y=11):

    linhas = quebrar_texto(texto, max_chars)

    for i, linha in enumerate(linhas):

        oled.text(linha, x, y + (i * espacamento_y))

    return y + (len(linhas) * espacamento_y)



# ==============================================================================

# 4. DRIVER E PROTOCOLO DO CC1101

# ==============================================================================



def escrever_registrador(addr, valor):

    cs.value(0)

    time.sleep_us(20)

    spi.write(bytes([addr, valor]))

    cs.value(1)

    time.sleep_us(20)



def ler_registrador(addr):

    cs.value(0)

    time.sleep_us(20)

    spi.write(bytes([addr | 0x80]))

    val = spi.read(1)[0]

    cs.value(1)

    time.sleep_us(20)

    return val



def strobe(comando):

    cs.value(0)

    time.sleep_us(20)

    spi.write(bytes([comando]))

    cs.value(1)

    time.sleep_us(20)



def ler_status(addr):

    """

    Lê um registrador de STATUS (endereços 0x30-0x3D, ex: RXBYTES, TXBYTES).

    Esses registradores exigem o bit de burst (0xC0) setado no cabeçalho SPI;

    sem ele, a leitura não é confiável (valor pode vir incorreto).

    """

    cs.value(0)

    time.sleep_us(20)

    spi.write(bytes([addr | 0xC0]))  # R/W=1 + Burst=1

    val = spi.read(1)[0]

    cs.value(1)

    time.sleep_us(20)

    return val



def inicializar_cc1101():

    strobe(0x36) # SIDLE

    escrever_registrador(0x0D, 0x10) # FREQ2 (~433.92 MHz)

    escrever_registrador(0x0E, 0xB0) # FREQ1

    escrever_registrador(0x0F, 0xD6) # FREQ0

    escrever_registrador(0x12, 0x02) # MDMCFG2 (2-FSK)

    escrever_registrador(0x15, 0x40) # DEVIATN

    escrever_registrador(0x08, 0x05) # PKTCTRL0 (Tamanho Variável + CRC)

    escrever_registrador(0x07, 0x04) # PKTCTRL1: APPEND_STATUS=1 (anexa RSSI + LQI/CRC_OK ao pacote)

    escrever_registrador(0x06, 0x3D) # PKTLEN (Máx 61 bytes)

    # IOCFG0 = 0x06: GDO0 sobe quando a sync word é detectada e desce quando o

    # pacote termina de chegar na FIFO (completo, com ou sem CRC válido).

    # Por isso o IRQ precisa estar na borda de DESCIDA (fim do pacote), não na

    # subida (que dispara ainda no meio da recepção, com a FIFO incompleta).

    escrever_registrador(0x02, 0x06) # IOCFG0

    escrever_registrador(0x3E, 0xC0) # PATABLE (+10 dBm)

    strobe(0x34) # SRX 📡



def callback_gdo0(pino):

    global pacote_recebido

    pacote_recebido = True



pino_gdo0.irq(handler=callback_gdo0, trigger=Pin.IRQ_FALLING)



def criar_pacote(dest_id, src_id, tipo_msg, seq_num, payload, is_retransmit=0):

    payload_bytes = payload.encode('utf-8') if isinstance(payload, str) else payload

    tamanho_total = 3 + len(payload_bytes)

    ctrl_byte = ((tipo_msg & 0x03) << 6) | ((is_retransmit & 0x01) << 5) | (seq_num & 0x0F)

    

    pacote = bytearray([tamanho_total, dest_id, src_id, ctrl_byte])

    pacote.extend(payload_bytes)

    return pacote



def enviar_pacote(pacote_bytes):

    strobe(0x36) # SIDLE

    strobe(0x33) # SCAL

    time.sleep_ms(2)

    strobe(0x36)

    strobe(0x3A) # FLUSH TX FIFO

    

    cs.value(0)

    time.sleep_us(20)

    spi.write(bytes([0x7F])) # TX FIFO burst

    spi.write(pacote_bytes)

    cs.value(1)

    time.sleep_us(20)

    

    strobe(0x35) # STX

    time.sleep_ms(10)

    strobe(0x34) # Retorna para SRX 📡



def ouvir_pacote():

    rx_bytes = ler_status(0x3B)  # RXBYTES — registrador de status, precisa de burst bit

    rx_bytes &= 0x7F  # bit 7 = flag de overflow; os 7 bits restantes = contagem real

    if rx_bytes > 64:  # a FIFO do CC1101 tem no máximo 64 bytes — valor maior = leitura corrompida

        strobe(0x36)  # SIDLE

        strobe(0x3A)  # FLUSH RX FIFO

        strobe(0x34)  # volta para SRX

        return None

    if rx_bytes > 0:

        cs.value(0)

        time.sleep_us(20)

        spi.write(bytes([0xFF])) # RX FIFO burst

        dados = spi.read(rx_bytes)

        cs.value(1)

        time.sleep_us(20)

        

        strobe(0x36) # SIDLE

        strobe(0x3A) # FLUSH RX FIFO

        strobe(0x34) # Retorna para SRX 📡

        

        # Com PKTCTRL1.APPEND_STATUS=1, o CC1101 anexa 2 bytes extras ao final

        # de cada pacote recebido: [RSSI] [LQI + bit7=CRC_OK]. Precisamos de

        # pelo menos 4 bytes de cabeçalho + 2 bytes de status = 6 no total.

        if len(dados) >= 6:

            length = dados[0]

            dest_id = dados[1]

            src_id = dados[2]

            ctrl_byte = dados[3]

            payload = dados[4:1+length]

            crc_lqi_byte = dados[-1]

            crc_ok = bool(crc_lqi_byte & 0x80)

            

            if not crc_ok:

                print("⚠️ Pacote descartado: CRC inválido (ruído de RF)")

                return None

            

            return {

                "dest_id": dest_id,

                "src_id": src_id,

                "tipo": (ctrl_byte >> 6) & 0x03,

                "reenvio": (ctrl_byte >> 5) & 0x01,

                "seq": ctrl_byte & 0x0F,

                "payload": payload

            }

    strobe(0x34)

    return None



def enviar_ack(dest_id, seq_num):

    pacote_ack = criar_pacote(dest_id=dest_id, src_id=MY_ID, tipo_msg=1, seq_num=seq_num, payload="")

    enviar_pacote(pacote_ack)



def tocar_buzzer():

    buzzer.freq(1000)

    buzzer.duty_u16(30000)

    time.sleep_ms(150)

    buzzer.duty_u16(0)



def processar_pacote_recebido(dest_id_local, dest_id_pacote, src_id, ctrl_byte, payload):
    if dest_id_pacote != dest_id_local and dest_id_pacote != 255:
        return None

    tipo = (ctrl_byte >> 6) & 0x03
    if tipo == 1:
        return None

    is_retransmit = (ctrl_byte & 0x20) >> 5
    seq_num = ctrl_byte & 0x0F

    # Envia o ACK imediatamente (inclusive para pacotes do Batalha Naval!)
    enviar_ack(dest_id=src_id, seq_num=seq_num)

    # Evita processar pacote duplicado caso o ACK anterior tenha se perdido
    if is_retransmit == 1 and seq_num == ultimos_seq.get(src_id):
        return None

    ultimos_seq[src_id] = seq_num

    # Agora sim processa o pacote do jogo (sem duplicar tiros/resultados)
    if batalha_naval.processar_pacote_naval(src_id, payload):
        return None

    texto = payload.decode('utf-8', 'ignore') if isinstance(payload, (bytes, bytearray)) else str(payload)
    msg_formatada = f"[{src_id}]: {texto}"
    mensagens_recebidas.append(msg_formatada)
    
    tocar_buzzer()
    return msg_formatada


def enviar_com_ack(dest_id, mensagem, max_tentativas=3, timeout_sec=0.5):

    global seq_transmissao

    seq_transmissao = (seq_transmissao + 1) % 16

    

    for tentativa in range(max_tentativas):

        is_retransmit = 1 if tentativa > 0 else 0

        pacote = criar_pacote(dest_id, MY_ID, tipo_msg=0, seq_num=seq_transmissao, 

                              payload=mensagem, is_retransmit=is_retransmit)

        

        enviar_pacote(pacote)

        

        inicio = time.ticks_ms()

        timeout_ms = int(timeout_sec * 1000)

        

        while time.ticks_diff(time.ticks_ms(), inicio) < timeout_ms:

            rx = ouvir_pacote()

            if rx and rx["dest_id"] == MY_ID and rx["src_id"] == dest_id and rx["tipo"] == 1 and rx["seq"] == seq_transmissao:

                return True

            time.sleep_ms(10)

        time.sleep_ms(30)

    return False



def executar_jamming_interrompivel(duracao_sec):

    """ Transmite sinal continuo monitorando o Botao B para parada imediata """

    strobe(0x36) # SIDLE

    pktctrl0_orig = ler_registrador(0x08)

    escrever_registrador(0x08, 0x02) # Modo de transmissao continua (PKTCTRL0)

    strobe(0x33) # SCAL

    time.sleep_ms(2)

    strobe(0x35) # STX (Inicia Jamming)

    

    inicio = time.ticks_ms()

    duracao_ms = duracao_sec * 1000

    interrompido = False

    

    while time.ticks_diff(time.ticks_ms(), inicio) < duracao_ms:

        # Botão B Pressionado: Interrupção imediata de segurança! 🛑

        if btn_b.value() == 0:

            interrompido = True

            break

            

        passado_sec = time.ticks_diff(time.ticks_ms(), inicio) // 1000

        restante_sec = max(0, duracao_sec - passado_sec)

        

        oled.fill(0)

        oled.text("! JAMMING ATIVO !", 0, 10)

        oled.text("Transmitindo...", 8, 35)

        oled.text(f"Restam: {restante_sec} s", 16, 60)

        oled.text("[B] ABORTAR", 20, 105)

        oled.show()

        

        time.sleep_ms(100)

        

    strobe(0x36) # SIDLE

    escrever_registrador(0x08, pktctrl0_orig) # Restaura registrador original

    strobe(0x34) # SRX

    

    return interrompido



# ==============================================================================

# 5. GESTÃO DE ENTRADAS DA INTERFACE

# ==============================================================================



def ler_controles():

    global joy_liberado, joy_x_liberado, btn_a_liberado, btn_b_liberado, btn_c_liberado

    

    val_y = joy_y.read_u16()

    nav = 0

    

    if val_y < 16384 and joy_liberado:

        nav = -1 # Cima ⬆️

        joy_liberado = False

    elif val_y > 49152 and joy_liberado:

        nav = 1  # Baixo ⬇️

        joy_liberado = False

    elif 16384 <= val_y <= 49152:

        joy_liberado = True

        

    # Eixo X do joystick (GPIO 27) - usado para mover o navio na horizontal
    # durante o posicionamento da Batalha Naval. Telas que não usam nav_x
    # simplesmente o ignoram.
    val_x = joy_x.read_u16()

    nav_x = 0

    if val_x < 16384 and joy_x_liberado:

        nav_x = 1 # Esquerda ⬅️

        joy_x_liberado = False

    elif val_x > 49152 and joy_x_liberado:

        nav_x = -1  # Direita ➡️

        joy_x_liberado = False

    elif 16384 <= val_x <= 49152:

        joy_x_liberado = True

        

    clique_a = False

    if btn_a.value() == 0 and btn_a_liberado:

        clique_a = True

        btn_a_liberado = False

    elif btn_a.value() == 1:

        btn_a_liberado = True

        

    clique_b = False

    if btn_b.value() == 0 and btn_b_liberado:

        clique_b = True

        btn_b_liberado = False

    elif btn_b.value() == 1:

        btn_b_liberado = True

        

    # Botão C (clique do próprio joystick) - usado para girar a orientação
    # do navio durante o posicionamento.
    clique_c = False

    if btn_c.value() == 0 and btn_c_liberado:

        clique_c = True

        btn_c_liberado = False

    elif btn_c.value() == 1:

        btn_c_liberado = True

        

    return nav, nav_x, clique_a, clique_b, clique_c



# ==============================================================================

# 6. RENDERIZAÇÃO DAS TELAS E MÁQUINA DE ESTADOS (128x128)

# ==============================================================================



def atualizar_interface(nav, nav_x, clique_a, clique_b, clique_c):

    global estado_atual, MY_ID, sel_id_temp, sel_menu, sel_frase, sel_destino, sel_tempo_jam, ultimo_envio_sucesso

    

    oled.fill(0)

    

    # --------------------------------------------------------------------------

    # TELA 0: DEFINIR ID

    # --------------------------------------------------------------------------

    if estado_atual == ESTADO_DEFINIR_ID:

        oled.text("=== DEFINE ID ===", 0, 10)

        oled.text("Use o Joystick", 8, 35)

        

        if nav_x != 0:

            sel_id_temp = max(1, min(254, sel_id_temp + nav_x))

            

        oled.text(f"ID Placa: < {sel_id_temp} >", 0, 60)

        oled.text("[A] Confirmar", 8, 105)

        

        if clique_a:

            MY_ID = sel_id_temp

            estado_atual = ESTADO_MENU_PRINCIPAL

            

    # --------------------------------------------------------------------------

    # TELA 1: MENU PRINCIPAL

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_MENU_PRINCIPAL:

        oled.text(f"=== MENU (ID:{MY_ID}) ===", 0, 10)

        opcoes = ["1.Enviar mensagem", "2.Msgs recebidas", "3.Jamming", "4.Batalha Naval"]

        

        if nav != 0:

            sel_menu = (sel_menu + nav) % len(opcoes)

            

        for idx, item in enumerate(opcoes):

            prefixo = " >" if idx == sel_menu else "  "

            oled.text(prefixo + item, 0, 35 + (idx * 20))

            

        if clique_a:

            if sel_menu == 0:

                estado_atual = ESTADO_SELECIONAR_FRASE

            elif sel_menu == 1:

                estado_atual = ESTADO_MENSAGENS_RECEBIDAS

            elif sel_menu == 2:

                estado_atual = ESTADO_JAMMING
            elif sel_menu == 3:
                
                estado_atual = batalha_naval.NAVAL_MENU

                

    # --------------------------------------------------------------------------

    # TELA 2: SELECIONAR FRASE

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_SELECIONAR_FRASE:

        oled.text("= Escolha Frase =", 0, 5)

        

        if nav != 0:

            sel_frase = (sel_frase + nav) % len(FRASES)

        

        # Janela de rolagem: mostra só algumas frases por vez, centralizadas

        # na seleção atual, com setas indicando que há mais itens acima/abaixo.

        ITENS_VISIVEIS = 4

        inicio = sel_frase - ITENS_VISIVEIS // 2

        inicio = max(0, min(inicio, len(FRASES) - ITENS_VISIVEIS))

        inicio = max(0, inicio)

        fim = min(len(FRASES), inicio + ITENS_VISIVEIS)

        

        y_pos = 22

        for idx in range(inicio, fim):

            f = FRASES[idx]

            prefixo = ">" if idx == sel_frase else " "

            linhas = quebrar_texto(f, max_chars=15)

            

            oled.text(prefixo + linhas[0], 0, y_pos)

            y_pos += 10

            for l in linhas[1:]:

                oled.text(" " + l, 0, y_pos)

                y_pos += 10

            y_pos += 3

        

        if inicio > 0:

            oled.text("^", 120, 20)

        if fim < len(FRASES):

            oled.text("v", 120, 110)

            

        if clique_a:

            estado_atual = ESTADO_CONFIRMAR_FRASE

        elif clique_b:

            estado_atual = ESTADO_MENU_PRINCIPAL



    # --------------------------------------------------------------------------

    # TELA 3: CONFIRMAR FRASE

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_CONFIRMAR_FRASE:

        oled.text("Enviar esta msg?", 0, 8)

        desenhar_texto_multilinhas(FRASES[sel_frase], x=0, y=28, max_chars=16, espacamento_y=11)

        oled.text("[A] Confirmar", 0, 92)

        oled.text("[B] Cancelar", 0, 108)

        

        if clique_a:

            estado_atual = ESTADO_SELECIONAR_DESTINO

        elif clique_b:

            estado_atual = ESTADO_SELECIONAR_FRASE



    # --------------------------------------------------------------------------

    # TELA 4: SELECIONAR DESTINO

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_SELECIONAR_DESTINO:

        oled.text("= Para quem? =", 0, 10)

        

        if nav != 0:

            sel_destino = max(1, min(255, sel_destino + nav))

            

        dest_str = "Broadcast" if sel_destino == 255 else f"No ID: {sel_destino}"

        oled.text(f"< {dest_str} >", 0, 45)

        oled.text("[A] Avancar", 0, 90)

        oled.text("[B] Voltar", 0, 105)

        

        if clique_a:

            estado_atual = ESTADO_CONFIRMAR_ENVIO

        elif clique_b:

            estado_atual = ESTADO_CONFIRMAR_FRASE



    # --------------------------------------------------------------------------

    # TELA 5: CONFIRMAR ENVIO FINAL

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_CONFIRMAR_ENVIO:

        oled.text("Confirmar envio?", 0, 10)

        dest_lbl = "Broadcast" if sel_destino == 255 else f"No {sel_destino}"

        oled.text(f"Destino: {dest_lbl}", 0, 35)

        

        oled.text("[A] Enviar Agora", 0, 85)

        oled.text("[B] Cancelar", 0, 105)

        

        if clique_a:

            oled.fill(0)

            oled.text("Enviando...", 20, 56)

            oled.show()

            

            ultimo_envio_sucesso = enviar_com_ack(sel_destino, FRASES[sel_frase])

            estado_atual = ESTADO_RESULTADO_ENVIO

        elif clique_b:

            estado_atual = ESTADO_SELECIONAR_DESTINO



    # --------------------------------------------------------------------------

    # TELA 6: RESULTADO DO ENVIO

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_RESULTADO_ENVIO:

        if ultimo_envio_sucesso:

            oled.text("=== SUCESSO ===", 4, 10)

            oled.text("Mensagem entregue", 0, 40)

            oled.text("com sucesso!", 0, 56)

            

            oled.text("[A/B] Menu Inicial", 0, 105)

            if clique_a or clique_b:

                estado_atual = ESTADO_MENU_PRINCIPAL

        else:

            oled.text("=== FALHA ===", 12, 10)

            oled.text("Sem confirmacao", 0, 35)

            oled.text("de recebimento!", 0, 50)

            

            oled.text("A: Tentar de novo", 0, 85)

            oled.text("B: Menu inicial", 0, 105)

            

            if clique_a:

                oled.fill(0)

                oled.text("Reenviando...", 12, 56)

                oled.show()

                ultimo_envio_sucesso = enviar_com_ack(sel_destino, FRASES[sel_frase])

            elif clique_b:

                estado_atual = ESTADO_MENU_PRINCIPAL



    # --------------------------------------------------------------------------

    # TELA 7: MENSAGENS RECEBIDAS

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_MENSAGENS_RECEBIDAS:

        oled.text("= Msgs Recebidas =", 0, 5)

        

        if not mensagens_recebidas:

            oled.text("Nenhuma msg...", 0, 50)

        else:

            y_pos = 22

            ultimas = mensagens_recebidas[-3:]

            for m in ultimas:

                y_pos = desenhar_texto_multilinhas(m, x=0, y=y_pos, max_chars=16, espacamento_y=10)

                y_pos += 4

                if y_pos > 95:

                    break

                

        oled.text("[B] Voltar", 0, 112)

        if clique_b:

            estado_atual = ESTADO_MENU_PRINCIPAL



    # --------------------------------------------------------------------------

    # TELA 8: MENU DE CONFIGURAÇÃO E EXECUÇÃO DE JAMMING (Incremento 5s)

    # --------------------------------------------------------------------------

    elif estado_atual == ESTADO_JAMMING:

        oled.text("=== JAMMING ===", 0, 10)

        oled.text("Ajuste o tempo:", 0, 35)

        

        # Altera o tempo de 5 em 5 segundos (entre 5s e 60s)

        if nav != 0:

            sel_tempo_jam = max(5, min(60, sel_tempo_jam + (nav * 5)))

            

        oled.text(f"Tempo: < {sel_tempo_jam} seg >", 0, 55)

        oled.text("[A] Iniciar Jam", 0, 90)

        oled.text("[B] Voltar Menu", 0, 105)

        

        if clique_a:

            interrompido = executar_jamming_interrompivel(sel_tempo_jam)

            

            oled.fill(0)

            if interrompido:

                oled.text("Jam Abortado!", 12, 56)

            else:

                oled.text("Jam Concluido!", 8, 56)

            oled.show()

            time.sleep(1.2)

            

            estado_atual = ESTADO_MENU_PRINCIPAL

        elif clique_b:

            estado_atual = ESTADO_MENU_PRINCIPAL

    # --------------------------------------------------------------------------
    # TELAS DO BATALHA NAVAL (estados >= 100, definidos em batalha_naval.py)
    # --------------------------------------------------------------------------
    elif estado_atual >= 100:
        novo = batalha_naval.renderizar_tela(estado_atual, oled, nav, nav_x, clique_a, clique_b, clique_c, ESTADO_MENU_PRINCIPAL)
        if novo is not None:
            estado_atual = novo

    oled.show()



# ==============================================================================

# 7. INICIALIZAÇÃO E LOOP PRINCIPAL

# ==============================================================================



batalha_naval.iniciar_modulo(enviar_com_ack, lambda: MY_ID, buzzer)
inicializar_cc1101()



while True:

    if pacote_recebido:

        pacote_recebido = False

        try:

            dados = ouvir_pacote()

            if dados:

                ctrl_byte = (dados["tipo"] << 6) | (dados["reenvio"] << 5) | dados["seq"]

                processar_pacote_recebido(

                    dest_id_local=MY_ID,

                    dest_id_pacote=dados["dest_id"],

                    src_id=dados["src_id"],

                    ctrl_byte=ctrl_byte,

                    payload=dados["payload"]

                )

        except Exception as e:

            # Nunca deixa um pacote malformado/ruído de RF travar o loop principal

            print("⚠️ Erro ao processar pacote recebido:", e)

            strobe(0x36)  # SIDLE

            strobe(0x3A)  # FLUSH RX FIFO

            strobe(0x34)  # volta para SRX

    # Um pacote de jogo (TIRO, RESULTADO, etc.) pode exigir trocar de tela
    # mesmo sem o jogador apertar nenhum botão. Isso roda em toda volta do
    # loop, não só quando um pacote chega agora, senão a tela fica presa
    # caso nenhum pacote novo chegue depois.
    if batalha_naval.jogo["proximo_estado"] is not None:
        estado_atual = batalha_naval.jogo["proximo_estado"]
        batalha_naval.jogo["proximo_estado"] = None

    nav, nav_x, clique_a, clique_b, clique_c = ler_controles()

    atualizar_interface(nav, nav_x, clique_a, clique_b, clique_c)

    

    time.sleep_ms(20)