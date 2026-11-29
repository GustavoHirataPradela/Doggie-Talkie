from machine import Pin, SPI
import time

# --- Configuração de Pinos da BitDogLab ---
CS_PIN = 17
GDO0_PIN = 20

cs = Pin(CS_PIN, Pin.OUT)
cs.value(1)
gdo0 = Pin(GDO0_PIN, Pin.IN)

spi = SPI(0, baudrate=100000, polarity=0, phase=0,
          sck=Pin(18), mosi=Pin(19), miso=Pin(16))

# --- Funções do Barramento SPI ---
def escrever_registrador(addr, valor):
    cs.value(0)
    time.sleep_us(20)
    spi.write(bytes([addr, valor]))
    cs.value(1)
    time.sleep_us(20)

def ler_registrador(addr):
    cs.value(0)
    time.sleep_us(20)
    spi.write(bytes([addr | 0x80])) # Bit 7 = 1 para leitura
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

# --- Inicialização do Rádio CC1101 ---
def inicializar_cc1101():
    strobe(0x36) # SIDLE (Coloca em espera para reconfiguração)
    
    # 1. Frequência Central: ~433.92 MHz (Cristal de 26 MHz)
    escrever_registrador(0x0D, 0x10) # FREQ2
    escrever_registrador(0x0E, 0xB0) # FREQ1
    escrever_registrador(0x0F, 0xD6) # FREQ0
    
    # 2. Configuração de Modem e Taxa de Dados (1.2 kbps / Bandwidth ~100 kHz)
    escrever_registrador(0x10, 0x87) # MDMCFG4: CHANBW = 101.5 kHz, DRATE_E = 7
    escrever_registrador(0x11, 0x83) # MDMCFG3: DRATE_M = 131 (Resulta em 1200.5 bps)
    escrever_registrador(0x12, 0x12) # MDMCFG2: Modulação GFSK + Detecção de Sync 16/16 bits
    escrever_registrador(0x13, 0xC2) # MDMCFG1: FEC Ativado (bit 7=1) + Preâmbulo de 8 bytes
    escrever_registrador(0x15, 0x31) # DEVIATN: Desvio de Frequência ~12.7 kHz
    
    # 3. Controle de Pacotes e Recursos de RF
    escrever_registrador(0x08, 0x45) # PKTCTRL0: Data Whitening ATIVADO + Tamanho Variável + CRC
    escrever_registrador(0x07, 0x04) # PKTCTRL1: APPEND_STATUS=1 (Anexa RSSI + LQI/CRC_OK ao final)
    escrever_registrador(0x06, 0x3D) # PKTLEN: Tamanho Máximo de Pacote (61 bytes)
    escrever_registrador(0x02, 0x06) # IOCFG0: Sinaliza GDO0 no final da recepção/transmissão
    
    # 4. Potência de Saída
    escrever_registrador(0x3E, 0xC0) # PATABLE: Potência Máxima (+10 dBm)
    
    # Reset da FIFO e Entrada em Recepção
    strobe(0x3A) # FLUSH RX FIFO
    strobe(0x34) # SRX 📡
# --- Construtor do Pacote ---
def criar_pacote(dest_id, src_id, tipo_msg, seq_num, payload, is_retransmit=0):
    """
    Monta o buffer de bytes do protocolo:
    [Length] [Dest_ID] [Src_ID] [Control_Byte] [Payload...]
    """
    payload_bytes = payload.encode('utf-8') if isinstance(payload, str) else payload
    tamanho_cabecalho = 3
    tamanho_total = tamanho_cabecalho + len(payload_bytes)
    
    # Construção do Byte de Controle:
    # Bit 7-6: Tipo (00=Dados, 01=ACK, 10=NACK)
    # Bit 5: Reenvio (0 ou 1)
    # Bit 4: Reservado (0)
    # Bit 3-0: Número de Sequência (0-15)
    ctrl_byte = ((tipo_msg & 0x03) << 6) | ((is_retransmit & 0x01) << 5) | (seq_num & 0x0F)
    
    pacote = bytearray()
    pacote.append(tamanho_total)
    pacote.append(dest_id)
    pacote.append(src_id)
    pacote.append(ctrl_byte)
    pacote.extend(payload_bytes)
    
    return pacote

# --- Funções de Transmissão e Recepção ---
def enviar_pacote(pacote_bytes):
    strobe(0x36) # SIDLE
    strobe(0x33) # SCAL (Calibração)
    time.sleep_ms(2)
    
    strobe(0x36) # SIDLE
    strobe(0x3A) # FLUSH TX FIFO
    
    cs.value(0)
    time.sleep_us(20)
    spi.write(bytes([0x7F])) # TX FIFO em modo burst
    spi.write(pacote_bytes)
    cs.value(1)
    time.sleep_us(20)
    
    strobe(0x35) # STX (Inicia transmissão)
    time.sleep_ms(10) # Aguarda finalização da emissão

def ouvir_pacote():
    """ Coloca o rádio em RX e tenta ler um pacote recebido. """
    strobe(0x36) # SIDLE
    strobe(0x34) # SRX (Entra no modo de recepção)
    
    # Verifica o número de bytes presentes na RX FIFO (registrador de status 0x3B)
    rx_bytes = ler_registrador(0x3B & 0x7F)
    
    if rx_bytes > 0:
        cs.value(0)
        time.sleep_us(20)
        spi.write(bytes([0xFF])) # RX FIFO modo burst (0x3F | 0xC0 = 0xFF)
        dados = spi.read(rx_bytes)
        cs.value(1)
        time.sleep_us(20)
        
        strobe(0x36) # SIDLE
        strobe(0x3A) # FLUSH RX FIFO
        
        if len(dados) >= 4:
            length = dados[0]
            dest_id = dados[1]
            src_id = dados[2]
            ctrl_byte = dados[3]
            payload = dados[4:1+length]
            
            tipo = (ctrl_byte >> 6) & 0x03
            reenvio = (ctrl_byte >> 5) & 0x01
            seq = ctrl_byte & 0x0F
            
            return {
                "dest_id": dest_id,
                "src_id": src_id,
                "tipo": tipo,
                "reenvio": reenvio,
                "seq": seq,
                "payload": payload
            }
    return None

def enviar_com_ack(dest_id, src_id, seq_num, mensagem, max_tentativas=3, timeout_sec=0.5):
    """ Envia dados com até 3 tentativas e aguarda ACK de 500ms cada. """
    for tentativa in range(max_tentativas):
        # Define Bit 5 como 1 a partir da 2ª tentativa
        is_retransmit = 1 if tentativa > 0 else 0
        
        pacote = criar_pacote(dest_id, src_id, tipo_msg=0, seq_num=seq_num, 
                              payload=mensagem, is_retransmit=is_retransmit)
        
        print(f"📡 Tentativa {tentativa + 1}/{max_tentativas} (Reenvio={is_retransmit})...")
        enviar_pacote(pacote)
        
        inicio = time.ticks_ms()
        timeout_ms = int(timeout_sec * 1000)
        
        # Aguarda ACK dentro do tempo limite (500ms)
        while time.ticks_diff(time.ticks_ms(), inicio) < timeout_ms:
            rx = ouvir_pacote()
            if rx and rx["dest_id"] == src_id and rx["src_id"] == dest_id and rx["tipo"] == 1 and rx["seq"] == seq_num:
                print(f"✅ ACK recebido com sucesso na tentativa {tentativa + 1}!")
                return True
            time.sleep_ms(10)
            
        time.sleep_ms(50) # Intervalo rápido para o rádio estabilizar
        
    print("❌ Falha: 3 tentativas esgotadas sem resposta de ACK.")
    return False

def jam(duracao_sec=5):
    """
    Transmite um sinal contínuo na frequência configurada (433.92 MHz)
    durante o tempo especificado em segundos.
    """
    print(f"⚠️ Iniciando transmissão contínua (Jamming) por {duracao_sec} segundos...")
    
    # 1. Coloca o rádio em estado de espera (IDLE)
    strobe(0x36) # SIDLE
    
    # 2. Configura o registrador PKTCTRL0 para modo de pacote de tamanho infinito (0x02)
    pktctrl0_original = ler_registrador(0x08)
    escrever_registrador(0x08, 0x02)
    
    # 3. Calibra e força a entrada no modo de transmissão (STX)
    strobe(0x33) # SCAL
    time.sleep_ms(2)
    strobe(0x35) # STX
    
    # 4. Mantém o sinal ativo no ar durante o tempo desejado
    time.sleep(duracao_sec)
    
    # 5. Interrompe a emissão (SIDLE) e restaura a configuração de tamanho variável (0x05)
    strobe(0x36) # SIDLE
    escrever_registrador(0x08, pktctrl0_original)
    
    print("🛑 Jamming finalizado. Rádio retornado ao estado normal (IDLE).")
    
# Histórico para registrar o último seq_num recebido de cada emissor
ultimos_seq = {}

def processar_pacote_recebido(dest_id_local, src_id, ctrl_byte, payload):
    """
    Processa um pacote recebido, trata duplicatas e responde com ACK.
    """
    # Extrai o Bit 5 (retransmissão) e os Bits 0-4 (número de sequência)
    is_retransmit = (ctrl_byte & 0x20) >> 5
    seq_num = ctrl_byte & 0x1F

    # 1. Checagem de Pacote Duplicado
    if is_retransmit == 1 and seq_num == ultimos_seq.get(src_id):
        print(f"🔄 Duplicata detectada do Nó {src_id} (seq: {seq_num}). Reenviando ACK...")
        enviar_ack(dest_id=src_id, seq_num=seq_num)
        return None  # Descarta o payload para não duplicar na tela

    # 2. Pacote Novo
    ultimos_seq[src_id] = seq_num
    enviar_ack(dest_id=src_id, seq_num=seq_num)
    
    print(f"📥 Pacote novo do Nó {src_id} (seq: {seq_num}): {payload}")
    return payload

pacote_recebido = False

def callback_gdo0(pino):
    global pacote_recebido
    pacote_recebido = True  # Sinaliza que há um pacote aguardando 🚩
    
# 1. Flag global e pino GPIO 20
PINO_GDO0_NUM = 20
pacote_recebido = False
# 3. Inicialização do pino e ativação da IRQ
pino_gdo0 = Pin(PINO_GDO0_NUM, Pin.IN)
pino_gdo0.irq(handler=callback_gdo0, trigger=Pin.IRQ_RISING)

MY_ID = 1# Identificador deste nó na rede

def selecionar_id_dispositivo(id_escolhido):
    global MY_ID  # 🔑 Permite alterar a variável global original
    MY_ID = id_escolhido
    print(f"🆔 ID da placa configurado para: {MY_ID}")

def enviar_ack(dest_id, seq_num):
    """ Monta e envia um pacote de confirmação (ACK). """
    pacote_ack = criar_pacote(
        dest_id=dest_id,
        src_id=MY_ID,
        tipo_msg=1,        # 1 = ACK
        seq_num=seq_num,
        payload=""
    )
    enviar_pacote(pacote_ack)

# --- Teste do Módulo ---
inicializar_cc1101()
print("⚙️ Módulo CC1101 com Protocolo de Enlace inicializado.")

print("🎧 Receptor ativo e aguardando pacotes...")

while True:
    if pacote_recebido:
        pacote_recebido = False  # Reset imediato da flag 🚩
        
        # Leitura da RX FIFO do CC1101
        dados = ouvir_pacote()
        if dados:
            # Reconstrói o ctrl_byte a partir dos campos lidos
            ctrl_byte = (dados["tipo"] << 6) | (dados["reenvio"] << 5) | dados["seq"]
            
            # Processa a mensagem e trata duplicatas/ACK
            processar_pacote_recebido(
                dest_id_local=MY_ID,
                src_id=dados["src_id"],
                ctrl_byte=ctrl_byte,
                payload=dados["payload"]
            )
    time.sleep_ms(10)  # Pequena pausa para economizar processamento
    