# Padaria Analytics

Gravador local para uma câmera Yoosee. O FFmpeg copia o vídeo H.265 via RTSP sobre TCP, grava arquivos MP4 de aproximadamente cinco minutos e descarta o áudio. O protótipo usa Python 3.11 ou superior, FFmpeg com suporte a `hybrid_fragmented` e FFprobe. A configuração foi testada com FFmpeg 8.0.1.

## Organização do projeto

- `mercator/recording/` reúne a captura RTSP, a validação do HD e o controle dos processos no Windows.
- `mercator/counting/` reúne a detecção offline e a contagem de passagens.
- `mercator/playback/` reúne a leitura das gravações e a linha do tempo do player.
- `recorder.py` e `count_people.py` são os comandos de entrada. `scripts/` reúne o registro da tarefa no Windows.
- `tests/` testa as duas partes. No PowerShell, rode `python -m unittest discover -s tests -v`.

## Preparar o Windows

Abra o PowerShell na pasta do projeto e confirme as ferramentas.

```powershell
python --version
ffmpeg -version
ffprobe -version
Get-TimeZone
```

Conecte o HD e identifique a letra pelo disco USB e pela capacidade. O exemplo usa `F:`. Substitua pela letra exibida no seu computador.

```powershell
Get-Disk | Format-Table Number, BusType, Size
Get-Partition | Format-Table DiskNumber, DriveLetter, Size
python .\recorder.py prepare-storage F:
```

O comando vincula a pasta `PadariaAnalytics` ao identificador do volume USB no Windows e salva a escolha no `config.json`. Uma troca de letra na mesma máquina é tratada pelo identificador. Ao trocar de HD, execute o comando novamente. Os caminhos de `ffmpeg` e `ffprobe` podem ser configurados por máquina nesse mesmo arquivo. Use os executáveis reais se o PATH apontar para atalhos de um gerenciador de pacotes.

Se o FFmpeg rejeitar a resposta de transporte da câmera, o campo `vlc` do `config.json` aceita o caminho do executável VLC. Nesse modo, o VLC abre o RTSP sobre TCP e repassa o H.265 por uma conexão HTTP restrita a `127.0.0.1`. O gravador encerra o VLC junto com cada sessão.

Crie o arquivo de configuração local e, no Bloco de Notas, preencha `RTSP_IP` com o IPv4 da câmera e `RTSP_PASSWORD` com a senha NVR. Use a senha como foi definida, inclusive caracteres especiais. O gravador lê esses valores ao iniciar.

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
notepad .env
python .\recorder.py check
```

O gravador omite a URL dos logs. A senha fica nesse arquivo local e a URL autenticada pode ser visível a processos Windows com acesso à linha de comando do programa que abre o RTSP. Use uma conta confiável e preserve a regra do `.gitignore` para `.env`.

## Testar e gravar manualmente

```powershell
python .\recorder.py run --duration 90
```

Depois que o teste terminar, localize o arquivo mais recente no HD. Ajuste a letra do exemplo.

```powershell
$clip = Get-ChildItem 'F:\PadariaAnalytics\recordings\cam01' -Recurse -Filter *.mp4 |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height -of json $clip.FullName
```

Confira uma faixa `video` com codec `hevc` e resolução de 1920 × 1080. Abra o arquivo no VLC e confira se o Yoosee continua exibindo o vídeo durante uma captura. Outros players também precisam oferecer suporte a HEVC. O tempo de teste inclui conexão e tentativas de reconexão. Os pontos de corte dependem dos quadros-chave da câmera.

Os segmentos contínuos fecham nos múltiplos de cinco minutos pelo relógio do Windows, no próximo quadro-chave. A primeira sessão pode começar no meio de um intervalo. Para esta câmera, o gravador monta a linha do tempo de reprodução a 15 FPS a partir dos quadros recebidos, preservando o vídeo H.265 original. `camera_frame_rate` deve corresponder à taxa real da câmera e esta configuração pressupõe vídeo com quadros I e P.

```powershell
python .\recorder.py run
```

Para parar, pressione Ctrl+C no console de execução ou use `python .ecorder.py stop` em outro PowerShell. Aguarde o estado `stopped` antes de abrir o segmento mais recente.

## Agendar para 05:00

Após validar o teste manual, registre a tarefa com a sua conta Windows.

```powershell
powershell.exe -NoProfile -File .\scripts\register_task.ps1
Start-ScheduledTask -TaskName PadariaAnalyticsRecorder
```

Confira o log da captura agendada e pare esse teste com `python .ecorder.py stop`. Confira a próxima execução às 05:00 no Agendador.

```powershell
Get-ScheduledTaskInfo -TaskName PadariaAnalyticsRecorder |
    Select-Object NextRunTime, LastRunTime, LastTaskResult
```

A tarefa executa na sessão da conta que a registrou. Mantenha a sessão conectada, o PC na tomada, a rede local acessível e o HD plugado. Nas configurações de Energia do Windows, defina a suspensão na tomada como **Nunca** durante a coleta. A tela pode apagar. O script aceita `-WakeToRun` se o computador oferecer suporte a despertar por tarefa. O disparo é diário, com recuperação de horário perdido, e a gravação segue até a parada manual ou um erro de armazenamento. Para suspender disparos futuros, use `Disable-ScheduledTask -TaskName PadariaAnalyticsRecorder` e solicite a parada do gravador.

## Acompanhar a coleta

- `PadariaAnalyticsecordingscam01` guarda os segmentos em uma pasta por tentativa de conexão. Consulte pastas e arquivos pelos horários.
- `PadariaAnalyticslogsecorder.log` registra a sessão, as reconexões e as paradas. `PadariaAnalyticsstatestatus.json` mostra o último estado e, durante a captura, o espaço livre e o tamanho acumulado.
- O gravador verifica o volume e o armazenamento em intervalos de 30 segundos, com piso inicial de 30 GB livres e limite de 400 GB de gravações. Ajuste `min_free_gb` e `max_recording_gb` no `config.json` com o gravador parado. Atingir um limite interrompe a captura preservando os arquivos.
- Cada arquivo é escrito como MP4 fragmentado e finalizado como MP4 comum. Após uma interrupção abrupta, confirme quais fragmentos do último arquivo são legíveis com o FFprobe ou VLC.

## Assistir às gravações

O player abre os clipes fechados em ordem cronológica e soma suas durações em uma barra única. No navegador, passe o mouse sobre a barra ou arraste no celular para ver uma miniatura com o horário do trecho. Use **Atualizar** para incluir os segmentos que fecharam depois de abrir a janela. Na pasta padrão da câmera, uma cópia recuperada e legível tem prioridade sobre o original correspondente.

Para abrir a interface responsiva no navegador deste computador, rode o comando abaixo. A interface seleciona as gravações por dia e reutiliza os MP4 do HD. O navegador precisa oferecer reprodução de HEVC. O servidor local serve as gravações em `127.0.0.1`.

Com o gravador ativo via VLC, **Ao vivo** mostra a câmera pelo mesmo fluxo local que alimenta a gravação. Clique na barra ou em um trecho para voltar ao histórico.

```powershell
python -m mercator.playback.server
```

Para abrir o player desktop via VLC de 64 bits, rode estes comandos na pasta do projeto. A primeira linha cria o ambiente Python se ele ainda não existir.

```powershell
if (-not (Test-Path .venv\Scripts\python.exe)) { py -3.11 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install python-vlc==3.0.21203
.\.venv\Scripts\python.exe .\player.py
```

## Testar a contagem de passagem

Use um clipe já fechado. O teste roda localmente em CPU com OpenCV e YOLOX-Nano, em um ambiente Python separado do gravador. O `config.doors.json` define os polígonos convexos `fora` e `dentro` com coordenadas normalizadas entre 0 e 1. Os nomes seguem o enquadramento da câmera.

```powershell
.\.venv\Scripts\python.exe .\count_people.py $clip.FullName
```

O comando mostra totais por porta e segundos dos cruzamentos no clipe. A confirmação usa a posição estimada dos pés dos dois lados da saída. As trilhas de detecção duram apenas enquanto a pessoa está visível por perto. Use `--preview` com um caminho PNG em disco local para conferir os polígonos e valide os limites com um trecho que mostre as portas abertas e pessoas atravessando.
