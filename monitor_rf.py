import sys
import time
import threading
from datetime import datetime
import numpy as np
from scipy.signal import firwin, lfilter
import os

if hasattr(os, "add_dll_directory"):
    base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    os.add_dll_directory(base_dir)

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QDoubleSpinBox, QSpinBox, QSlider, QCheckBox, QPushButton,
    QTextEdit, QTableWidget, QTableWidgetItem, QHeaderView, QGroupBox,
    QFormLayout, QSplitter, QTabWidget, QListWidget
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject, QRectF, QPointF
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
import pyqtgraph as pg

try:
    from rtlsdr import RtlSdr
    HAS_RTLSDR = True
except Exception:
    HAS_RTLSDR = False


# ==============================================================================
# 1. DECODIFICADOR DE PROTOCOLO CC1101 & BATALHA NAVAL
# ==============================================================================

SYNC_WORD = 0xD391

NAVAL_OPCODES = {
    0x01: "CONVITE DE JOGO",
    0x02: "CONVITE ACEITO",
    0x03: "CONVITE RECUSADO",
    0x04: "JOGADOR PRONTO",
    0x05: "TIRO",
    0x06: "RESULTADO DO TIRO",
    0x07: "FIM DE JOGO",
    0x08: "DESISTÊNCIA",
}

NAVAL_RESULTADOS = {
    0: "Tiro n'água!",
    1: "Impacto! (Acertou)",
    2: "Navio afundado!",
    3: "Impacto recebido!",
}


def cc1101_crc16(data: bytes) -> int:
    """Calcula o CRC-16 padrão do hardware CC1101 (polinômio 0x8005, init 0xFFFF)."""
    crc = 0xFFFF
    for byte in data:
        for i in range(8):
            bit = (byte >> (7 - i)) & 1
            msb = (crc >> 15) & 1
            crc = ((crc << 1) & 0xFFFF)
            if msb ^ bit:
                crc ^= 0x8005
    return crc


def interpretar_payload(tipo_msg: int, payload: bytes) -> tuple[str, str]:
    """Traduz o quadro bruto em categoria e descrição didática."""
    if tipo_msg == 1:
        return "ACK", "Confirmação de recebimento"

    if len(payload) >= 2 and payload[0] == 0xAA:
        op = payload[1]
        a = payload[2] if len(payload) > 2 else 0
        b = payload[3] if len(payload) > 3 else 0
        c = payload[4] if len(payload) > 4 else 0
        nome_op = NAVAL_OPCODES.get(op, f"OPCODE 0x{op:02X}")

        if op == 0x01:
            detalhe = f"{nome_op} -> Desafiando o adversário"
        elif op == 0x02:
            detalhe = f"{nome_op} -> Iniciando posicionamento"
        elif op == 0x03:
            detalhe = f"{nome_op} -> Desafio rejeitado"
        elif op == 0x04:
            detalhe = f"{nome_op} -> Navios posicionados"
        elif op == 0x05:
            letra_linha = chr(ord('A') + a) if 0 <= a <= 25 else str(a + 1)
            detalhe = f"{nome_op} -> Célula {letra_linha}{b + 1} (Linha {a + 1}, Col {b + 1})"
        elif op == 0x06:
            letra_linha = chr(ord('A') + a) if 0 <= a <= 25 else str(a + 1)
            res_txt = NAVAL_RESULTADOS.get(c, f"Res={c}")
            detalhe = f"{nome_op} em {letra_linha}{b + 1} ({a + 1},{b + 1}) -> {res_txt}"
        elif op == 0x07:
            detalhe = f"{nome_op} -> Vencedor: Nó {a}"
        elif op == 0x08:
            detalhe = f"{nome_op} -> Jogador abandonou a partida"
        else:
            detalhe = f"{nome_op} (a={a}, b={b}, c={c})"

        return "BATALHA NAVAL", detalhe

    texto = payload.decode("utf-8", errors="replace").strip()
    return "MENSAGEM", f'"{texto}"' if texto else "(vazio)"


# ==============================================================================
# 2. DSP & DEMODULADOR 2-FSK EM TEMPO REAL (115.051 kBaud)
# ==============================================================================

class DemoduladorCC1101:
    """
    Demodula pacotes 2-FSK do CC1101 (Sync 0xD391, ~115.051 kBaud, Length + CRC16)
    com buffer contínuo entre blocos e rastreamento automático de clock/DC.
    """
    def __init__(self, sample_rate=1_024_000, channel_offset_hz=200_000):
        self.fs = sample_rate
        self.offset_hz = channel_offset_hz
        self.baud_rate = 115_051.0
        self.spb = self.fs / self.baud_rate  # ~8.9004 amostras/bit

        self.taps = firwin(41, cutoff=130_000, fs=self.fs)
        self.zi = np.zeros(len(self.taps) - 1, dtype=np.complex64)
        self.phase_acc = 0.0
        self.last_sample = np.complex64(0)
        self.tail_fm = np.array([], dtype=np.float32)
        self.tail_pwr = np.array([], dtype=np.float32)

    def reset(self, sample_rate, channel_offset_hz):
        self.fs = sample_rate
        self.offset_hz = channel_offset_hz
        self.spb = self.fs / self.baud_rate
        self.taps = firwin(41, cutoff=130_000, fs=self.fs)
        self.zi = np.zeros(len(self.taps) - 1, dtype=np.complex64)
        self.phase_acc = 0.0
        self.last_sample = np.complex64(0)
        self.tail_fm = np.array([], dtype=np.float32)
        self.tail_pwr = np.array([], dtype=np.float32)

    def processar_iq(self, iq: np.ndarray) -> list[dict]:
        # 1. Translada o canal de 433.92 MHz para banda base (0 Hz)
        n = np.arange(len(iq), dtype=np.float32)
        phases = self.phase_acc - 2.0 * np.pi * (self.offset_hz / self.fs) * n
        self.phase_acc = float((phases[-1] - 2.0 * np.pi * (self.offset_hz / self.fs)) % (2.0 * np.pi))
        bb = iq * np.exp(1j * phases).astype(np.complex64)

        # 2. Filtra o canal
        bb_filt, self.zi = lfilter(self.taps, 1.0, bb, zi=self.zi)

        # 3. Potência instantânea e Discriminador FM contínuo
        potencia = np.abs(bb_filt) ** 2
        estendido = np.concatenate(([self.last_sample], bb_filt))
        self.last_sample = bb_filt[-1]
        fm_demod = np.angle(estendido[1:] * np.conj(estendido[:-1])).astype(np.float32)

        if len(self.tail_fm) > 0:
            fm_total = np.concatenate((self.tail_fm, fm_demod))
            pwr_total = np.concatenate((self.tail_pwr, potencia))
        else:
            fm_total = fm_demod
            pwr_total = potencia

        overlap = int(self.spb * 180)
        self.tail_fm = fm_total[-overlap:].copy()
        self.tail_pwr = pwr_total[-overlap:].copy()

        piso = np.median(pwr_total)
        pico = np.max(pwr_total)
        if pico < max(piso * 5.0, 1e-5):
            return []

        # 4. Segmenta cada rajada individualmente
        limiar = max(pico * 0.12, piso * 3.5)
        ativo = pwr_total > limiar

        idx_ativos = np.where(ativo)[0]
        if len(idx_ativos) < int(self.spb * 32):
            return []

        quebras = np.where(np.diff(idx_ativos) > int(self.spb * 10))[0] + 1
        grupos = np.split(idx_ativos, quebras)

        pacotes_encontrados = []
        vistos = set()

        for grp in grupos:
            if len(grp) < int(self.spb * 32):
                continue
            ini = max(0, grp[0] - int(self.spb * 4))
            fim = min(len(fm_total), grp[-1] + int(self.spb * 4))
            if fim <= overlap // 2:
                continue

            pkts = self._extrair_pacotes_da_rajada(fm_total[ini:fim])
            for p in pkts:
                chave = (p["src_id"], p["dest_id"], p["tipo"], p["seq"], p["hex_bruto"])
                if chave not in vistos:
                    vistos.add(chave)
                    pacotes_encontrados.append(p)

        return pacotes_encontrados

    def _extrair_pacotes_da_rajada(self, fm_rajada: np.ndarray) -> list[dict]:
        n_amostras = len(fm_rajada)
        if n_amostras < int(self.spb * 40):
            return []

        dc_offset = np.mean(fm_rajada)
        fm_c = fm_rajada - dc_offset

        sync_pattern = np.array([1, 1, 0, 1, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0, 0, 1], dtype=np.uint8)

        for fator_spb in (1.0, 0.992, 1.008, 0.985, 1.015):
            spb_teste = self.spb * fator_spb
            passo_fase = max(1, int(round(spb_teste / 4.0)))

            for fase_inicial in range(0, int(round(spb_teste)), passo_fase):
                bits = self._amostrar_com_pll(fm_c, fase_inicial, spb_teste)
                n_bits = len(bits)
                if n_bits < 40:
                    continue

                idx = 0
                while idx <= n_bits - 40:
                    if np.sum(bits[idx : idx + 16] == sync_pattern) >= 15:
                        pkt = self._decodificar_apos_sync(bits[idx + 16 :])
                        if pkt is not None:
                            return [pkt]
                    idx += 1

        return []

    @staticmethod
    def _amostrar_com_pll(fm_c: np.ndarray, fase_inicial: float, spb: float) -> np.ndarray:
        n = len(fm_c)
        pos = float(fase_inicial)
        bits = []
        sinal_anterior = 1 if fm_c[min(int(round(pos)), n - 1)] > 0 else -1

        while pos < n - 1:
            idx = int(round(pos))
            val = fm_c[idx]
            sinal_atual = 1 if val > 0 else -1
            bits.append(1 if sinal_atual > 0 else 0)

            if sinal_atual != sinal_anterior and idx >= int(spb):
                meio_anterior = pos - (spb * 0.5)
                idx_meio = int(round(meio_anterior))
                if 0 <= idx_meio < n:
                    erro = fm_c[idx_meio] * sinal_atual
                    pos -= np.clip(erro * 0.15, -0.35, 0.35)

            sinal_anterior = sinal_atual
            pos += spb

        return np.array(bits, dtype=np.uint8)

    def _decodificar_apos_sync(self, bits_restantes: np.ndarray) -> dict | None:
        if len(bits_restantes) < 8:
            return None

        length = self._bits_para_byte(bits_restantes[:8])
        if length < 3 or length > 61:
            return None

        total_bytes = 1 + length + 2
        total_bits = total_bytes * 8
        if len(bits_restantes) < total_bits:
            return None

        quadro = bytearray()
        for i in range(total_bytes):
            quadro.append(self._bits_para_byte(bits_restantes[i * 8:(i + 1) * 8]))

        dados_sem_crc = bytes(quadro[:-2])
        crc_recebido = (quadro[-2] << 8) | quadro[-1]

        if cc1101_crc16(dados_sem_crc) != crc_recebido:
            return None

        dest_id = dados_sem_crc[1]
        src_id = dados_sem_crc[2]
        ctrl_byte = dados_sem_crc[3]
        payload = dados_sem_crc[4:]

        tipo = (ctrl_byte >> 6) & 0x03
        reenvio = bool((ctrl_byte >> 5) & 0x01)
        seq = ctrl_byte & 0x0F
        categoria, descricao = interpretar_payload(tipo, payload)

        return {
            "timestamp": datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "src_id": src_id,
            "dest_id": dest_id,
            "tipo": tipo,
            "reenvio": reenvio,
            "seq": seq,
            "categoria": categoria,
            "descricao": descricao,
            "hex_bruto": dados_sem_crc.hex(" ").upper(),
        }

    @staticmethod
    def _bits_para_byte(bits8: np.ndarray) -> int:
        val = 0
        for b in bits8:
            val = (val << 1) | int(b)
        return val


# ==============================================================================
# 3. WORKER DE CAPTURA DO RTL-SDR (THREAD SEPARADA)
# ==============================================================================

class SdrWorker(QObject):
    espectro_pronto = pyqtSignal(np.ndarray, np.ndarray)
    pacote_decodificado = pyqtSignal(dict)
    log_mensagem = pyqtSignal(str)
    status_alterado = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.rodando = False
        self.sdr = None
        self.freq_alvo_hz = 433_920_000
        self.offset_dc_hz = 200_000
        self.sample_rate = 1_024_000
        self.ganho = 15
        self.ppm = 0
        self.dc_corr = True
        self.fft_size = 1024
        self.janela = np.hanning(self.fft_size).astype(np.float32)
        self.demod = DemoduladorCC1101(self.sample_rate, self.offset_dc_hz)

    def iniciar(self, freq_hz, sample_rate, ganho, ppm, dc_corr):
        if self.rodando:
            return
        self.freq_alvo_hz = int(freq_hz)
        self.sample_rate = int(sample_rate)
        self.ganho = ganho
        self.ppm = int(ppm)
        self.dc_corr = dc_corr
        self.demod.reset(self.sample_rate, self.offset_dc_hz)

        self.rodando = True
        threading.Thread(target=self._loop_captura, daemon=True).start()

    def parar(self):
        self.rodando = False

    def atualizar_ganho(self, ganho):
        self.ganho = ganho
        if self.sdr is not None:
            try:
                self.sdr.gain = ganho
            except Exception:
                pass

    def _loop_captura(self):
        if not HAS_RTLSDR:
            self.log_mensagem.emit("ERRO: Biblioteca 'pyrtlsdr' não encontrada.")
            self.rodando = False
            self.status_alterado.emit(False)
            return

        try:
            self.sdr = RtlSdr()
            self.sdr.set_direct_sampling(0)
            self.log_mensagem.emit("RTLSDR-OPEN (#0): Success")

            freq_sintonia = self.freq_alvo_hz - self.offset_dc_hz
            self.sdr.sample_rate = self.sample_rate
            self.log_mensagem.emit(f"RTLSDR-SET_SAMPLE_RATE to {self.sample_rate/1e6:.3f}M: Success")

            self.sdr.center_freq = freq_sintonia
            self.log_mensagem.emit(f"RTLSDR-SET_FREQUENCY to {self.freq_alvo_hz/1e6:.2f}M (offset -200k): Success")

            if self.ppm != 0:
                self.sdr.freq_correction = self.ppm
                self.log_mensagem.emit(f"RTLSDR-SET_FREQ_CORRECTION to {self.ppm}: Success")

            self.sdr.gain = self.ganho
            self.log_mensagem.emit(f"RTLSDR-SET_RF_GAIN to {self.sdr.gain} dB: Success")
            self.log_mensagem.emit("RTLSDR: successfully started rx mode")
            self.status_alterado.emit(True)

            freqs_mhz = (np.fft.fftshift(np.fft.fftfreq(self.fft_size, 1.0 / self.sample_rate)) + freq_sintonia) / 1e6

            while self.rodando:
                iq = self.sdr.read_samples(65536).astype(np.complex64)

                if self.dc_corr:
                    iq = iq - np.mean(iq)

                bloco = iq[:self.fft_size] * self.janela
                spec = np.fft.fftshift(np.fft.fft(bloco))
                psd_db = 20.0 * np.log10(np.abs(spec) / self.fft_size + 1e-12)
                self.espectro_pronto.emit(freqs_mhz, psd_db)

                for pkt in self.demod.processar_iq(iq):
                    self.pacote_decodificado.emit(pkt)

        except Exception as e:
            self.log_mensagem.emit(f"RTLSDR-ERROR: {e}")
        finally:
            if self.sdr is not None:
                try:
                    self.sdr.close()
                except Exception:
                    pass
                self.sdr = None
            self.rodando = False
            self.log_mensagem.emit("RTLSDR: stopped rx mode")
            self.status_alterado.emit(False)


# ==============================================================================
# 4. INTERFACE GRÁFICA (ESPECTRO + ESPECTADOR BATALHA NAVAL)
# ==============================================================================

class TabuleiroNavalCanvas(QWidget):
    """
    Renderiza graficamente o tabuleiro de ataque 6x6 de um jogador
    (estilo radar naval com coordenadas A-F / 1-6).
    """
    def __init__(self, titulo_lado: str, cor_destaque: str, parent=None):
        super().__init__(parent)
        self.titulo_lado = titulo_lado
        self.cor_destaque = QColor(cor_destaque)
        self.jogador_id: int | None = None
        self.acertos = 0
        self.total_celulas = 7  # Navios [3, 2, 2]
        self.status_jogador = "Aguardando sinal RF..."
        self.eh_turno_atual = False
        self.vencedor = False
        self.grid = [[None for _ in range(6)] for _ in range(6)]
        self.ultimo_alvo: tuple[int, int] | None = None
        self.setMinimumSize(340, 390)

    def resetar(self):
        self.jogador_id = None
        self.acertos = 0
        self.status_jogador = "Aguardando sinal RF..."
        self.eh_turno_atual = False
        self.vencedor = False
        self.grid = [[None for _ in range(6)] for _ in range(6)]
        self.ultimo_alvo = None
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()

        bg_rect = QRectF(4, 4, w - 8, h - 8)
        painter.setBrush(QColor("#141923"))
        borda_cor = QColor("#2ECC71") if self.vencedor else (
            self.cor_destaque if self.eh_turno_atual else QColor("#2A3241")
        )
        painter.setPen(QPen(borda_cor, 2.5 if (self.eh_turno_atual or self.vencedor) else 1.2))
        painter.drawRoundedRect(bg_rect, 10, 10)

        painter.setPen(self.cor_destaque)
        font_titulo = QFont("Segoe UI", 12, QFont.Weight.Bold)
        painter.setFont(font_titulo)
        id_txt = f"NÓ {self.jogador_id}" if self.jogador_id is not None else "NÓ --"
        painter.drawText(QRectF(16, 12, w - 32, 24), Qt.AlignmentFlag.AlignLeft, f"{self.titulo_lado} • {id_txt}")

        painter.setPen(QColor("#E2E8F0"))
        font_placar = QFont("Consolas", 11, QFont.Weight.Bold)
        painter.setFont(font_placar)
        painter.drawText(
            QRectF(16, 14, w - 32, 24),
            Qt.AlignmentFlag.AlignRight,
            f"Alvos: {self.acertos}/{self.total_celulas}"
        )

        painter.setPen(QColor("#2ECC71") if self.vencedor else QColor("#94A3B8"))
        painter.setFont(QFont("Segoe UI", 9))
        status_exibir = "🏆 VENCEDOR DA PARTIDA!" if self.vencedor else self.status_jogador
        painter.drawText(QRectF(16, 36, w - 32, 20), Qt.AlignmentFlag.AlignLeft, status_exibir)

        margem_topo = 68
        margem_base = 20
        margem_lat = 28
        area_disp = min(w - 2 * margem_lat - 24, h - margem_topo - margem_base - 24)
        cel = max(28.0, area_disp / 6.0)
        grid_w = cel * 6.0
        ox = (w - grid_w) / 2.0 + 10
        oy = margem_topo + 18

        painter.setPen(QColor("#64748B"))
        painter.setFont(QFont("Consolas", 10, QFont.Weight.Bold))
        for i in range(6):
            painter.drawText(
                QRectF(ox + i * cel, oy - 22, cel, 18),
                Qt.AlignmentFlag.AlignCenter,
                str(i + 1)
            )
            painter.drawText(
                QRectF(ox - 24, oy + i * cel, 20, cel),
                Qt.AlignmentFlag.AlignCenter,
                chr(ord("A") + i)
            )

        for l in range(6):
            for c in range(6):
                rx = ox + c * cel
                ry = oy + l * cel
                rect = QRectF(rx + 2, ry + 2, cel - 4, cel - 4)
                estado = self.grid[l][c]

                if estado == "AGUA":
                    painter.setBrush(QColor("#0F2942"))
                elif estado in ("ACERTO", "AFUNDOU"):
                    painter.setBrush(QColor("#451A1A"))
                elif estado == "PENDENTE":
                    painter.setBrush(QColor("#3B2F13"))
                else:
                    painter.setBrush(QColor("#0B1320"))

                if self.ultimo_alvo == (l, c):
                    painter.setPen(QPen(QColor("#FACC15"), 2.0))
                else:
                    painter.setPen(QPen(QColor("#1E293B"), 1.0))

                painter.drawRoundedRect(rect, 5, 5)

                cx, cy = rx + cel / 2.0, ry + cel / 2.0
                raio = cel * 0.26

                if estado == "AGUA":
                    painter.setPen(QPen(QColor("#38BDF8"), 2.0))
                    painter.setBrush(QColor("#0284C7"))
                    painter.drawEllipse(QPointF(cx, cy), raio * 0.75, raio * 0.75)

                elif estado in ("ACERTO", "AFUNDOU"):
                    cor_x = QColor("#FF3B30") if estado == "AFUNDOU" else QColor("#F97316")
                    painter.setPen(QPen(cor_x, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    painter.drawLine(QPointF(cx - raio, cy - raio), QPointF(cx + raio, cy + raio))
                    painter.drawLine(QPointF(cx + raio, cy - raio), QPointF(cx - raio, cy + raio))

                elif estado == "PENDENTE":
                    painter.setPen(QPen(QColor("#FACC15"), 1.8))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(QPointF(cx, cy), raio, raio)


class EspectadorBatalhaNavalWidget(QWidget):
    """
    Tela de Espectador RF que reconstrói a partida de Batalha Naval em tempo real
    a partir dos pacotes interceptados de ambos os jogadores, com proteção contra
    perda e reenvio de pacotes.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.id_esq: int | None = None
        self.id_dir: int | None = None
        self.prontos: set[int] = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        top_bar = QHBoxLayout()
        self.lbl_banner = QLabel("MODO ESPECTADOR • Aguardando pacotes da Batalha Naval em 433.92 MHz...")
        self.lbl_banner.setStyleSheet(
            "background-color: #1E293B; color: #38BDF8; font-weight: bold; "
            "font-size: 13px; padding: 8px 12px; border-radius: 6px;"
        )
        top_bar.addWidget(self.lbl_banner, stretch=1)

        btn_reset = QPushButton("Resetar Partida")
        btn_reset.setStyleSheet(
            "background-color: #334155; color: #F8FAFC; font-weight: bold; "
            "padding: 8px 14px; border-radius: 6px;"
        )
        btn_reset.clicked.connect(self.resetar_partida)
        top_bar.addWidget(btn_reset)
        layout.addLayout(top_bar)

        boards_layout = QHBoxLayout()
        boards_layout.setSpacing(16)

        self.board_esq = TabuleiroNavalCanvas("JOGADOR 1 (MENOR ID)", "#38BDF8")
        self.board_dir = TabuleiroNavalCanvas("JOGADOR 2 (MAIOR ID)", "#F472B6")

        boards_layout.addWidget(self.board_esq)
        boards_layout.addWidget(self.board_dir)
        layout.addLayout(boards_layout, stretch=1)

        legenda = QLabel(
            "Legenda dos Ataques:   [ ◎ Mira Amarela = Tiro enviado ]    "
            "[ ● Azul = Tiro n'água ]    [ ✕ Laranja/Vermelho = Navio atingido / afundado ]"
        )
        legenda.setStyleSheet("color: #94A3B8; font-size: 11px; padding: 2px 4px;")
        legenda.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(legenda)

        self.log_jogadas = QListWidget()
        self.log_jogadas.setMaximumHeight(125)
        self.log_jogadas.setStyleSheet(
            "background-color: #0F172A; color: #E2E8F0; font-family: Consolas; "
            "font-size: 12px; border: 1px solid #1E293B; border-radius: 6px;"
        )
        layout.addWidget(self.log_jogadas)

    def resetar_partida(self):
        self.id_esq = None
        self.id_dir = None
        self.prontos.clear()
        self.board_esq.resetar()
        self.board_dir.resetar()
        self.log_jogadas.clear()
        self.lbl_banner.setText("MODO ESPECTADOR • Tabuleiros limpos. Aguardando nova partida...")

    def _garantir_jogadores(self, id_a: int, id_b: int):
        if id_a == id_b or id_a == 0xFF or id_b == 0xFF:
            return
        menor, maior = min(id_a, id_b), max(id_a, id_b)
        if self.id_esq != menor or self.id_dir != maior:
            self.id_esq = menor
            self.id_dir = maior
            self.board_esq.jogador_id = menor
            self.board_dir.jogador_id = maior
            self.board_esq.update()
            self.board_dir.update()

    def _board_por_id(self, node_id: int) -> TabuleiroNavalCanvas | None:
        if node_id == self.id_esq:
            return self.board_esq
        if node_id == self.id_dir:
            return self.board_dir
        return None

    def processar_pacote(self, pkt: dict):
        """Recebe cada pacote decodificado pelo DemoduladorCC1101 e atualiza os tabuleiros."""
        hex_str = pkt.get("hex_bruto", "")
        raw = bytes.fromhex(hex_str) if hex_str else b""
        if len(raw) < 6 or raw[4] != 0xAA:
            return

        dest_id = raw[1]
        src_id = raw[2]
        op = raw[5]
        a = raw[6] if len(raw) > 6 else 0
        b = raw[7] if len(raw) > 7 else 0
        c = raw[8] if len(raw) > 8 else 0
        ts = pkt.get("timestamp", "")

        if op == 0x01 and (self.board_esq.vencedor or self.board_dir.vencedor):
            self.resetar_partida()

        self._garantir_jogadores(src_id, dest_id)
        b_src = self._board_por_id(src_id)
        b_dest = self._board_por_id(dest_id)

        if op == 0x01:  # OP_CONVITE
            self.lbl_banner.setText(f"CONVITE DE BATALHA: Nó {src_id} desafiou o Nó {dest_id}!")
            if b_src:
                b_src.status_jogador = "Enviou convite de desafio"
            if b_dest:
                b_dest.status_jogador = "Recebendo convite..."
            self._registrar(f"[{ts}] Nó {src_id} convidou Nó {dest_id} para Batalha Naval.")

        elif op == 0x02:  # OP_ACEITAR
            self.lbl_banner.setText(f"DESAFIO ACEITO: Nós {self.id_esq} e {self.id_dir} posicionando navios...")
            if b_src:
                b_src.status_jogador = "Posicionando frota..."
            if b_dest:
                b_dest.status_jogador = "Posicionando frota..."
            self._registrar(f"[{ts}] Nó {src_id} aceitou o desafio! Posicionando frotas.")

        elif op == 0x03:  # OP_RECUSAR
            self.lbl_banner.setText(f"CONVITE RECUSADO pelo Nó {src_id}.")
            self._registrar(f"[{ts}] Nó {src_id} recusou o convite.")

        elif op == 0x04:  # OP_PRONTO
            self.prontos.add(src_id)
            if b_src:
                b_src.status_jogador = "Frota pronta!"
            if len(self.prontos) >= 2 and self.id_esq is not None:
                self.board_esq.eh_turno_atual = True
                self.board_dir.eh_turno_atual = False
                self.board_esq.status_jogador = "SUA VEZ DE ATIRAR"
                self.board_dir.status_jogador = "Aguardando disparo..."
                self.lbl_banner.setText(f"BATALHA INICIADA! Turno do Nó {self.id_esq} (Menor ID).")
            else:
                self.lbl_banner.setText(f"Nó {src_id} pronto! Aguardando oponente...")
            self._registrar(f"[{ts}] Nó {src_id} confirmou frota pronta.")

        elif op == 0x05:  # OP_TIRO
            coord = f"{chr(ord('A') + a)}{b + 1}" if 0 <= a < 6 else f"({a+1},{b+1})"
            self.lbl_banner.setText(f"DISPARO EM CURSO: Nó {src_id} atirou em {coord}!")

            # Se o adversário tinha um tiro PENDENTE cujo OP_RESULTADO se perdeu no SDR,
            # mas agora ele já está atirando de volta, resolve a célula pendente como ÁGUA.
            if b_dest:
                for l_ant in range(6):
                    for c_ant in range(6):
                        if b_dest.grid[l_ant][c_ant] == "PENDENTE":
                            b_dest.grid[l_ant][c_ant] = "AGUA"

            if b_src and 0 <= a < 6 and 0 <= b < 6:
                # Nunca rebaixa um ACERTO/AFUNDOU já confirmado caso seja reenvio atrasado
                if b_src.grid[a][b] not in ("ACERTO", "AFUNDOU"):
                    b_src.grid[a][b] = "PENDENTE"
                b_src.ultimo_alvo = (a, b)
                b_src.status_jogador = f"Atirou em {coord} (aguardando...)"
                b_src.eh_turno_atual = False
            if b_dest:
                b_dest.status_jogador = f"Sob ataque em {coord}!"
            self._registrar(f"[{ts}] Nó {src_id} disparou contra Nó {dest_id} na célula {coord}.")

        elif op == 0x06:  # OP_RESULTADO
            if len(raw) < 9:
                return  # Ignora pacote incompleto para não interpretar c=0 como água por engano
            coord = f"{chr(ord('A') + a)}{b + 1}" if 0 <= a < 6 else f"({a+1},{b+1})"
            atacante = b_dest
            defensor = b_src
            if atacante and 0 <= a < 6 and 0 <= b < 6:
                estado_anterior = atacante.grid[a][b]
                if c == 0:
                    # Nunca sobrescreve um impacto já confirmado nesta célula
                    if estado_anterior not in ("ACERTO", "AFUNDOU"):
                        atacante.grid[a][b] = "AGUA"
                    txt_res = "Tiro n'água!"
                elif c == 1:
                    if estado_anterior != "AFUNDOU":
                        atacante.grid[a][b] = "ACERTO"
                    if estado_anterior not in ("ACERTO", "AFUNDOU"):
                        atacante.acertos += 1
                    txt_res = "IMPACTO!"
                elif c == 2:
                    atacante.grid[a][b] = "AFUNDOU"
                    if estado_anterior not in ("ACERTO", "AFUNDOU"):
                        atacante.acertos += 1
                    txt_res = "NAVIO AFUNDADO!"
                else:
                    return

                atacante.ultimo_alvo = (a, b)
                atacante.status_jogador = f"{coord}: {txt_res}"
                atacante.eh_turno_atual = False
                if defensor:
                    defensor.eh_turno_atual = True
                    defensor.status_jogador = "SUA VEZ DE ATIRAR"

                self.lbl_banner.setText(f"RESULTADO ({coord}): {txt_res} • Próximo turno: Nó {src_id}")
                self._registrar(f"[{ts}] Resultado em {coord} (tiro do Nó {dest_id}): {txt_res}")

        elif op == 0x07:  # OP_FIM_JOGO
            vencedor_id = a
            self.lbl_banner.setText(f"🏆 FIM DE JOGO! O Nó {vencedor_id} venceu a Batalha Naval!")
            for brd in (self.board_esq, self.board_dir):
                brd.eh_turno_atual = False
                if brd.jogador_id == vencedor_id:
                    brd.vencedor = True
                else:
                    brd.status_jogador = "Frota destruída (Derrota)"
            self._registrar(f"[{ts}] FIM DE JOGO — Vencedor: Nó {vencedor_id}!")

        elif op == 0x08:  # OP_DESISTIR
            vencedor_id = dest_id
            self.lbl_banner.setText(f"🏳️ DESISTÊNCIA: Nó {src_id} abandonou. Vitória do Nó {vencedor_id}!")
            if b_src:
                b_src.status_jogador = "Desistiu da partida"
                b_src.eh_turno_atual = False
            if b_dest:
                b_dest.vencedor = True
                b_dest.eh_turno_atual = False
            self._registrar(f"[{ts}] Nó {src_id} desistiu! Vitória do Nó {vencedor_id}.")

        self.board_esq.update()
        self.board_dir.update()

    def _registrar(self, texto: str):
        self.log_jogadas.insertItem(0, texto)


class SpectrumSnifferWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CC1101 Spectrum & Protocol Analyzer (RTL-SDR V4)")
        self.resize(1360, 820)
        self._aplicar_tema_escuro()

        self.worker = SdrWorker()
        self.worker.espectro_pronto.connect(self.atualizar_graficos)
        self.worker.pacote_decodificado.connect(self.adicionar_pacote_timeline)
        self.worker.log_mensagem.connect(self.adicionar_log)
        self.worker.status_alterado.connect(self.atualizar_botoes)

        self.max_hold = None
        self.waterfall_linhas = 120
        self.waterfall_data = np.full((self.waterfall_linhas, 1024), -90.0, dtype=np.float32)

        self._construir_ui()

    def _aplicar_tema_escuro(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #232629;
                color: #eff0f1;
                font-family: 'Segoe UI', Arial, sans-serif;
                font-size: 12px;
            }
            QTabWidget::pane {
                border: 1px solid #3d4146;
            }
            QTabBar::tab {
                background-color: #1b1e20;
                color: #b8c0c8;
                padding: 8px 18px;
                border: 1px solid #3d4146;
                border-bottom: none;
                font-weight: bold;
            }
            QTabBar::tab:selected {
                background-color: #2c3035;
                color: #3daee9;
                border-top: 2px solid #3daee9;
            }
            QGroupBox {
                border: 1px solid #3d4146;
                border-radius: 4px;
                margin-top: 10px;
                padding-top: 10px;
                font-weight: bold;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 8px;
                padding: 0 4px;
            }
            QSpinBox, QDoubleSpinBox {
                background-color: #1b1e20;
                border: 1px solid #4d5258;
                padding: 4px;
                color: #ffffff;
            }
            QPushButton {
                background-color: #31363b;
                border: 1px solid #4d5258;
                border-radius: 4px;
                padding: 8px 14px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #3daee9;
                color: #1b1e20;
            }
            QPushButton:disabled {
                color: #666a6e;
                background-color: #26292c;
            }
            QTextEdit {
                background-color: #141618;
                border: 1px solid #3d4146;
                font-family: 'Consolas', 'Courier New', monospace;
                font-size: 11px;
                color: #b8c0c8;
            }
            QTableWidget {
                background-color: #181a1d;
                alternate-background-color: #1f2226;
                border: 1px solid #3d4146;
                gridline-color: #2c3035;
                font-family: 'Consolas', 'Courier New', monospace;
                font-size: 12px;
            }
            QHeaderView::section {
                background-color: #2c3035;
                color: #eff0f1;
                padding: 5px;
                border: 1px solid #3d4146;
                font-weight: bold;
            }
        """)

    def _construir_ui(self):
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        # ======================================================================
        # ABA 1: ANALISADOR DE ESPECTRO & PROTOCOLO
        # ======================================================================
        aba_espectro = QWidget()
        layout_principal = QHBoxLayout(aba_espectro)

        painel_esq = QWidget()
        painel_esq.setFixedWidth(360)
        layout_esq = QVBoxLayout(painel_esq)

        grupo_cfg = QGroupBox("Device Settings (RTL-SDR V4)")
        form = QFormLayout(grupo_cfg)

        self.spin_freq = QDoubleSpinBox()
        self.spin_freq.setRange(24.0, 1700.0)
        self.spin_freq.setDecimals(3)
        self.spin_freq.setSingleStep(0.01)
        self.spin_freq.setValue(433.920)
        self.spin_freq.setSuffix(" MHz")
        form.addRow("Frequency:", self.spin_freq)

        self.spin_sr = QDoubleSpinBox()
        self.spin_sr.setRange(0.25, 2.40)
        self.spin_sr.setDecimals(3)
        self.spin_sr.setValue(1.024)
        self.spin_sr.setSuffix(" MSPS")
        form.addRow("Sample rate:", self.spin_sr)

        gain_box = QHBoxLayout()
        self.slider_gain = QSlider(Qt.Orientation.Horizontal)
        self.slider_gain.setRange(0, 49)
        self.slider_gain.setValue(15)
        self.lbl_gain = QLabel("15 dB")
        self.lbl_gain.setFixedWidth(45)
        self.slider_gain.valueChanged.connect(self._ao_mudar_ganho)
        gain_box.addWidget(self.slider_gain)
        gain_box.addWidget(self.lbl_gain)
        form.addRow("RF Gain:", gain_box)

        self.spin_ppm = QSpinBox()
        self.spin_ppm.setRange(-100, 100)
        self.spin_ppm.setValue(0)
        self.spin_ppm.setSuffix(" ppm")
        form.addRow("Freq. correction:", self.spin_ppm)

        self.chk_dc = QCheckBox("Apply DC correction")
        self.chk_dc.setChecked(True)
        form.addRow("", self.chk_dc)

        layout_esq.addWidget(grupo_cfg)

        box_btns = QHBoxLayout()
        self.btn_start = QPushButton("● Start")
        self.btn_start.setStyleSheet("color: #2ecc71;")
        self.btn_start.clicked.connect(self.iniciar_captura)

        self.btn_stop = QPushButton("■ Stop")
        self.btn_stop.setStyleSheet("color: #e74c3c;")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.parar_captura)

        self.btn_clear = QPushButton("↻ Clear")
        self.btn_clear.setStyleSheet("color: #3daee9;")
        self.btn_clear.clicked.connect(self.limpar_tudo)

        box_btns.addWidget(self.btn_start)
        box_btns.addWidget(self.btn_stop)
        box_btns.addWidget(self.btn_clear)
        layout_esq.addLayout(box_btns)

        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.append("Pronto. Conecte o RTL-SDR V4 e clique em Start.")
        self.txt_log.append("Dica: Use Ganho entre 5 e 20 dB com placas na mesa.")
        layout_esq.addWidget(self.txt_log)

        layout_principal.addWidget(painel_esq)

        splitter_dir = QSplitter(Qt.Orientation.Vertical)

        pg.setConfigOptions(antialias=False)
        self.plot_fft = pg.PlotWidget()
        self.plot_fft.setBackground("#141618")
        self.plot_fft.showGrid(x=True, y=True, alpha=0.25)
        self.plot_fft.setLabel("left", "Potência", units="dB")
        self.plot_fft.setLabel("bottom", "Frequência", units="MHz")
        self.plot_fft.setYRange(-95, 5)

        self.linha_portadora = pg.InfiniteLine(pos=433.92, angle=90, pen=pg.mkPen("#f39c12", style=Qt.PenStyle.DashLine))
        self.plot_fft.addItem(self.linha_portadora)

        self.curva_max = self.plot_fft.plot(pen=pg.mkPen("#c0392b", width=1.2), name="Max Hold")
        self.curva_atual = self.plot_fft.plot(pen=pg.mkPen("#ecf0f1", width=1.2), name="Espectro")
        splitter_dir.addWidget(self.plot_fft)

        self.plot_wf = pg.PlotWidget()
        self.plot_wf.setBackground("#141618")
        self.plot_wf.setLabel("left", "Tempo", units="quadros")
        self.plot_wf.hideAxis("bottom")
        self.img_wf = pg.ImageItem()
        self.plot_wf.addItem(self.img_wf)

        cores = [
            (18, 12, 42),
            (88, 24, 110),
            (185, 55, 110),
            (245, 135, 35),
            (255, 245, 130),
        ]
        cmap = pg.ColorMap(pos=np.linspace(0.0, 1.0, len(cores)), color=cores)
        self.img_wf.setLookupTable(cmap.getLookupTable())
        self.img_wf.setLevels([-85, -15])
        splitter_dir.addWidget(self.plot_wf)

        grupo_timeline = QGroupBox("Timeline da Conversa (Pacotes CC1101 Demodulados em Tempo Real)")
        layout_tl = QVBoxLayout(grupo_timeline)

        self.tabela = QTableWidget(0, 6)
        self.tabela.setHorizontalHeaderLabels([
            "Hora", "Origem → Destino", "Tipo", "Seq", "Categoria", "Conteúdo Decodificado"
        ])
        self.tabela.setAlternatingRowColors(True)
        self.tabela.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tabela.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        header = self.tabela.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        layout_tl.addWidget(self.tabela)

        splitter_dir.addWidget(grupo_timeline)
        splitter_dir.setSizes([250, 220, 320])

        layout_principal.addWidget(splitter_dir, stretch=1)

        # ======================================================================
        # ABA 2: ESPECTADOR DA BATALHA NAVAL
        # ======================================================================
        self.espectador_naval = EspectadorBatalhaNavalWidget()

        self.tabs.addTab(aba_espectro, "Analisador de Espectro & Protocolo")
        self.tabs.addTab(self.espectador_naval, "Espectador: Batalha Naval")

    def _ao_mudar_ganho(self, valor):
        self.lbl_gain.setText(f"{valor} dB")
        self.worker.atualizar_ganho(valor)

    def iniciar_captura(self):
        self.max_hold = None
        freq_hz = self.spin_freq.value() * 1e6
        sr_hz = self.spin_sr.value() * 1e6
        self.linha_portadora.setPos(self.spin_freq.value())
        self.worker.iniciar(
            freq_hz=freq_hz,
            sample_rate=sr_hz,
            ganho=self.slider_gain.value(),
            ppm=self.spin_ppm.value(),
            dc_corr=self.chk_dc.isChecked(),
        )

    def parar_captura(self):
        self.worker.parar()

    def limpar_tudo(self):
        self.max_hold = None
        self.waterfall_data.fill(-90.0)
        self.img_wf.setImage(self.waterfall_data.T, autoLevels=False)
        self.tabela.setRowCount(0)
        self.txt_log.clear()

    def atualizar_botoes(self, rodando: bool):
        self.btn_start.setEnabled(not rodando)
        self.btn_stop.setEnabled(rodando)
        self.spin_freq.setEnabled(not rodando)
        self.spin_sr.setEnabled(not rodando)

    def adicionar_log(self, msg: str):
        self.txt_log.append(msg)

    def atualizar_graficos(self, freqs_mhz: np.ndarray, psd_db: np.ndarray):
        if self.max_hold is None or len(self.max_hold) != len(psd_db):
            self.max_hold = psd_db.copy()
        else:
            self.max_hold = np.maximum(self.max_hold, psd_db)

        self.curva_atual.setData(freqs_mhz, psd_db)
        self.curva_max.setData(freqs_mhz, self.max_hold)

        self.waterfall_data = np.roll(self.waterfall_data, 1, axis=0)
        self.waterfall_data[0, :] = psd_db
        self.img_wf.setImage(self.waterfall_data.T, autoLevels=False)

    def adicionar_pacote_timeline(self, pkt: dict):
        # 1. Atualiza o Espectador de Batalha Naval em tempo real
        self.espectador_naval.processar_pacote(pkt)

        # 2. Insere na tabela do Analisador de Espectro
        row = self.tabela.rowCount()
        self.tabela.insertRow(row)

        dest_txt = "Broadcast (255)" if pkt["dest_id"] == 255 else f"Nó {pkt['dest_id']}"
        rota = f"Nó {pkt['src_id']}  →  {dest_txt}"

        if pkt["tipo"] == 1:
            tipo_txt = "ACK"
            cor = QColor("#7f8c8d")
        else:
            tipo_txt = "REENVIO" if pkt["reenvio"] else "DADOS"
            paleta_nos = [QColor("#3daee9"), QColor("#2ecc71"), QColor("#f39c12"), QColor("#e84393")]
            cor = paleta_nos[pkt["src_id"] % len(paleta_nos)]

        itens = [
            QTableWidgetItem(pkt["timestamp"]),
            QTableWidgetItem(rota),
            QTableWidgetItem(tipo_txt),
            QTableWidgetItem(str(pkt["seq"])),
            QTableWidgetItem(pkt["categoria"]),
            QTableWidgetItem(pkt["descricao"]),
        ]

        for col, item in enumerate(itens):
            item.setForeground(cor)
            if col in (0, 2, 3):
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tabela.setItem(row, col, item)

        self.tabela.scrollToBottom()

    def closeEvent(self, event):
        self.worker.parar()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    janela = SpectrumSnifferWindow()
    janela.show()
    sys.exit(app.exec())