<div align="center">
  <img src="doggie_talkie_banner.jpg" alt="Doggie Talkie Banner" width="800">
</div>

# 🐶📡 Doggie Talkie

Sistema de comunicação sem fio em radiofrequência (**433,92 MHz**) e análise de espectro desenvolvido para a placa educacional **BitDogLab V7** (RP2040) equipada com o transceptor **CC1101**, acompanhado de uma estação desktop em Python para demodulação ao vivo e modo espectador via **RTL-SDR V4**.

> **Disciplina:** Projeto de Sistemas Embarcados — FEEC / UNICAMP  
> **Autores:** Gustavo Hirata Pradela & João Pedro Schultz de Oliveira

---

## 📋 Sobre o Projeto

O **Doggie Talkie** transforma conceitos fundamentais de telecomunicações — modulação digital (2-FSK), enquadramento de dados, controle de acesso ao meio, verificação de integridade (CRC-16), confirmação de entrega (**ACK**) e interferência de canal — em uma plataforma interativa, visual e gamificada.

### Principais Funcionalidades

* **💬 Comunicador Walkie-Talkie (Unicast e Broadcast):** Envio e recebimento de mensagens pré-definidas entre nós identificados por IDs individuais (`1` a `254`) ou em modo *Broadcast* (`255`), com até 3 tentativas automáticas de retransmissão e confirmação por ACK.
* **🚢 Batalha Naval via Rádio (Multiplayer 6×6):** Jogo completo jogado diretamente no display OLED da BitDogLab utilizando o joystick e os botões físicos, com posicionamento de frota (navios de tamanhos `3`, `2` e `2`), turnos sincronizados via RF, efeitos sonoros dedicados no *buzzer* PWM e tolerância à perda/duplicação de pacotes.
* **⚡ Gerador de Interferência (*Jamming*) Didático:** Transmissão contínua de portadora em 433,92 MHz com duração configurável (`5s` a `60s`) e parada imediata de emergência pelo botão `[B]`, permitindo observar na prática o bloqueio de canal.
* **📊 Analisador de Espectro & Modo Espectador no PC (`monitor_rf.py`):** Interface gráfica em **PyQt6 + PyQtGraph** conectada a um receptor **RTL-SDR V4** que exibe o espectro FFT e o *Waterfall* em tempo real, demodula os quadros 2-FSK do CC1101 ao vivo e reconstrói os tabuleiros das partidas de Batalha Naval em andamento.

---

## 🛠️ Hardware Necessário

### Por Nó (mínimo 2 nós para comunicação)
* **1x Placa BitDogLab V7** (Raspberry Pi Pico / RP2040, display OLED SH1107 `128×128`, joystick analógico, botões A/B/C e buzzer PWM)
* **1x Módulo Transceptor RF CC1101** (433 MHz) com antena
* **1x Cabo Micro-USB / USB-C** para alimentação e gravação do firmware

### Estação de Monitoramento (Opcional)
* **1x Receptor RTL-SDR V4** com antena
* **1x Computador** com Python 3.10+

### Pinagem (BitDogLab V7 ↔ Periféricos)

| Periférico | Interface | Pinos (GPIO) |
| :--- | :--- | :--- |
| **CC1101 (Rádio RF)** | `SPI0` + IRQ | `MISO=16`, `CS=17`, `SCK=18`, `MOSI=19`, `GDO0=20` |
| **Display OLED SH1107** | `I2C1` | `SDA=2`, `SCL=3` (`400 kHz`) |
| **Joystick Analógico** | `ADC` | `Eixo Y=26`, `Eixo X=27` |
| **Botões** | `GPIO (Pull-Up)` | `Botão A=5`, `Botão B=6`, `Botão C (SW)=10` |
| **Buzzer** | `PWM` | `GPIO=21` |

---

## 📁 Estrutura do Repositório

```text
doggie-talkie/
├── firmware/                  # Arquivos executados na BitDogLab (MicroPython)
│   ├── main.py                # Máquina de estados principal, UI OLED e driver/protocolo CC1101
│   ├── batalha_naval.py       # Lógica multiplayer, protocolo de jogo, áudio PWM e telas 6x6
│   ├── sh1107.py              # Driver I2C otimizado para o display OLED 128x128
│   └── cc1101.py              # Módulo standalone de testes e inicialização do rádio CC1101
├── desktop/                   # Estação de telemetria e análise de espectro no PC
│   └── monitor_rf.py          # Demodulador 2-FSK RTL-SDR, FFT/Waterfall e Modo Espectador
├── docs/                      # Materiais pedagógicos e documentação técnica
├── doggie_talkie_banner.jpg   # Banner principal do projeto
└── README.md
```

---

## 📡 Arquitetura do Protocolo de Enlace

### Camada Física (CC1101)
* **Frequência Central:** `433,92 MHz` (`FREQ2:FREQ1:FREQ0 = 0x10:0xB0:0xD6`)
* **Modulação:** `2-FSK` com desvio de frequência de `~25 kHz`
* **Integridade e Status:** Tamanho de pacote variável (`PKTLEN = 61 bytes`), **CRC-16** calculado em hardware e `APPEND_STATUS = 1` (anexa `RSSI` e `LQI/CRC_OK` ao final de cada quadro recebido)
* **Potência de Saída:** `+10 dBm` (`PATABLE = 0xC0`)

### Estrutura do Quadro (Software)

```text
+----------+-----------+----------+--------------+-------------------+
|  Length  |  Dest_ID  |  Src_ID  | Control Byte |      Payload      |
| (1 Byte) | (1 Byte)  | (1 Byte) |   (1 Byte)   |  (até 57 Bytes)   |
+----------+-----------+----------+--------------+-------------------+
```

* **`Dest_ID`:** ID do nó destinatário (`1` a `254`) ou `255` para *Broadcast*.
* **`Control Byte`:**
  * **Bits 7–6 (`Tipo`):** `00` = Dados, `01` = ACK, `10` = NACK
  * **Bit 5 (`Reenvio`):** `1` se o quadro for uma retransmissão
  * **Bits 3–0 (`Seq`):** Número de sequência cíclico (`0` a `15`) para descarte de duplicatas

---

## 🚀 Como Executar

### 1. Instalação na BitDogLab (MicroPython)
1. Certifique-se de que a BitDogLab esteja com o firmware **MicroPython** instalado.
2. Utilizando o **Thonny IDE** (ou `mpremote`), envie os seguintes arquivos para a raiz da placa:
   * `main.py`
   * `batalha_naval.py` *(renomeie `batalha_naval_2.py` para `batalha_naval.py`, caso necessário)*
   * `sh1107.py`
3. Reinicie as placas. Na tela inicial, utilize o **Joystick (Esquerda/Direita)** para atribuir um ID único a cada placa (ex.: `ID 1` e `ID 2`) e pressione **`[A]`** para entrar no menu.

### 2. Execução do Monitor RF no PC (`monitor_rf.py`)
1. Instale as dependências Python necessárias:
   ```bash
   pip install numpy scipy pyrtlsdr PyQt6 pyqtgraph
   ```
2. Conecte o dongle **RTL-SDR V4** ao computador e inicie a aplicação:
   ```bash
   python desktop/monitor_rf.py
   ```
3. Configure a frequência para **`433.920 MHz`**, ajuste o ganho de RF entre **`10 dB` e `20 dB`** e clique em **`Start`** para acompanhar o espectro e as partidas ao vivo.

---

## 🎮 Controles Rápidos na Placa

| Botão / Controle | Função Geral | Na Batalha Naval |
| :--- | :--- | :--- |
| **Joystick (Cima / Baixo)** | Navega nos menus e ajusta valores | Move navio (vertical) / seleciona linha de tiro |
| **Joystick (Esq. / Dir.)** | Seleciona ID da placa | Move navio (horizontal) / seleciona coluna de tiro |
| **Botão `[A]`** | Confirmar / Enviar | Confirma posição do navio / Efetua disparo |
| **Botão `[B]`** | Voltar / Cancelar / Abortar Jamming | Desfaz último navio posicionado / Desiste da partida |
| **Botão `[C]` (Clique Joy)** | — | Alterna orientação do navio (`Horizontal` / `Vertical`) |

---

## 📄 Licença

Este projeto foi desenvolvido para fins acadêmicos e educacionais na **FEEC/UNICAMP**. Sinta-se à vontade para utilizar, estudar e adaptar o código em aulas e oficinas de sistemas embarcados e telecomunicações.
