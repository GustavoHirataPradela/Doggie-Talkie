# Driver SH1107 I2C Otimizado para OLED 128x128 (BitDogLab V7)
import framebuf

class SH1107_I2C(framebuf.FrameBuffer):
    def __init__(self, width=128, height=128, i2c=None, addr=0x3C):
        self.width = width
        self.height = height
        self.i2c = i2c
        self.addr = addr
        self.pages = self.height // 8
        self.buffer = bytearray(self.pages * self.width)
        super().__init__(self.buffer, self.width, self.height, framebuf.MONO_VLSB)
        self.init_display()

    def write_cmd(self, cmd):
        self.i2c.writeto(self.addr, bytes([0x00, cmd]))

    def write_data(self, buf):
        self.i2c.writeto(self.addr, b'\x40' + buf)

    def init_display(self):
        cmds = [
            0xAE,        # Display OFF
            0x00,        # Coluna baixa = 0
            0x10,        # Coluna alta = 0
            0xDC, 0x00,  # Linha de início de escrita = 0
            0x81, 0x50,  # Contraste (0x00 a 0xFF)
            0x20,        # Modo de endereçamento por página
            0xA0,        # Mapeamento de segmento (A0: Normal, A1: Espelhado Horizontal)
            0xC0,        # Varredura vertical (C0: Normal, C8: Invertido Vertical)
            0x40,        # Endereço de linha inicial = 0
            0xA4,        # Exibição normal
            0xA6,        # Não invertido
            0xA8, 0x7F,  # Multiplex Ratio: 128 linhas completas (0x7F = 127)
            0xD3, 0x00,  # Offset de exibição = 0
            0xD5, 0x50,  # Frequência do oscilador
            0xD9, 0x22,  # Período de pré-carga
            0xDB, 0x35,  # Nível VCOMH
            0xAD, 0x8F,  # Habilita bomba de carga DC-DC interna
            0xAF         # Display ON
        ]
        for cmd in cmds:
            self.write_cmd(cmd)
        self.fill(0)
        self.show()

    def show(self):
        for page in range(self.pages):
            self.write_cmd(0xB0 + page)  # Seleciona a página (0 a 15)
            self.write_cmd(0x00)         # Reseta endereço de coluna baixa
            self.write_cmd(0x10)         # Reseta endereço de coluna alta
            start = page * self.width
            end = start + self.width
            self.write_data(self.buffer[start:end])