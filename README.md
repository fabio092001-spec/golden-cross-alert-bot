# Golden Cross Alert Bot

Scanner Python per azioni quotate negli USA, con notifiche Telegram per:
- EMA 50 che si avvicina alla EMA 200 (soglie 5%, 3%, 1%)
- Golden Cross EMA 50 sopra EMA 200
- recupero rialzista del prezzo sopra EMA 200 e SMA 200
- RSI(14), MACD, volume vs media 20 giorni e pendenza delle EMA
- confronto aggiuntivo con SMA 200
- alert quando il prezzo chiude entro l'1% dalla SMA 200
- alert quando il range giornaliero testa la SMA 200 (tolleranza predefinita 0,3%)
- avviso distinto per test della SMA 200 con candela rialzista che chiude sopra la media (possibile rimbalzo, non conferma)

## Importante: limiti della versione gratuita

Questa versione usa:
- NasdaqTrader Symbol Directory per costruire l'universo dei simboli quotati su Nasdaq/NYSE/NYSE American.
- `yfinance` per i dati storici Yahoo Finance.

Non è un feed professionale né garantisce copertura, tempestività o disponibilità di ogni simbolo. Yahoo Finance può applicare limiti, restituire dati mancanti o modificare l'accesso. Il bot è quindi un sistema di screening best-effort, non un sistema di trading o esecuzione ordini.

La scansione può richiedere molto tempo con migliaia di ticker. GitHub Actions offre esecuzioni cloud pianificate, ma non è un processo sempre acceso: parte all'orario pianificato e termina al completamento. I piani gratuiti hanno limiti di minuti e concorrenza. Se il run supera i limiti, ridurre l'universo o passare a un provider/API e hosting dedicati.

## 1. Crea il bot Telegram

1. Apri Telegram e cerca `@BotFather`.
2. Invia `/newbot`, scegli nome e username.
3. Copia il token generato: trattalo come una password.
4. Apri la chat con il nuovo bot e premi **Start**.
5. Per ottenere il chat ID, apri nel browser:
   `https://api.telegram.org/bot<TUO_TOKEN>/getUpdates`
   Cerca `message.chat.id` nella risposta. Non condividere token o risposta pubblicamente.

## 2. Crea un repository GitHub

1. Crea un repository GitHub nuovo, preferibilmente **Private**.
2. Carica tutti i file di questa cartella mantenendo la struttura.
3. In **Settings → Secrets and variables → Actions → New repository secret**, aggiungi:
   - `TELEGRAM_BOT_TOKEN` = token BotFather
   - `TELEGRAM_CHAT_ID` = chat ID personale
4. In **Settings → Actions → General → Workflow permissions**, consenti `Read and write permissions`.
5. Apri **Actions**, abilita i workflow se richiesto e avvia **Golden Cross daily scan → Run workflow**.

Il workflow pianifica la scansione dal lunedì al venerdì alle 23:30 UTC, dopo la chiusura del mercato USA. GitHub Actions non garantisce l'esecuzione al minuto esatto.

## 3. Configurazione

Modifica `config.json`:
- `max_tickers: 0` = nessun limite applicato dal bot; un numero positivo limita il test ai primi N simboli in ordine alfabetico.
- `min_price: 1.0` e `min_avg_volume: 100000` = filtri di liquidità per evitare molti titoli estremamente illiquidi. Impostali a `0` per disattivarli.
- `distance_thresholds: [5, 3, 1]` = percentuali di distanza EMA50-EMA200.
- `sma200_near_pct: 1.0` = alert se la chiusura è entro l'1% dalla SMA 200, sopra o sotto.
- `sma200_touch_tolerance_pct: 0.3` = considera testata la SMA 200 quando il range giornaliero incrocia la fascia di tolleranza dello 0,3%.
- `sma200_rearm_pct: 1.5` = riattiva gli alert SMA quando il prezzo si allontana oltre l'1,5% dalla media.
- `batch_size` e `pause_seconds` regolano il carico sulle richieste Yahoo.

Per una prima prova, è consigliato `max_tickers: 300` e poi aumentare gradualmente. Con `max_tickers: 0` il bot tenta l'intero universo recuperato da NasdaqTrader, ma la durata e il successo dipendono dai limiti del provider gratuito.

## 4. Definizione delle soglie

La distanza è calcolata come:

`(EMA200 - EMA50) / EMA200 * 100`

Quindi:
- 5%, 3%, 1%: EMA50 è ancora sotto EMA200 e le medie convergono.
- 0% o valore negativo: EMA50 ha raggiunto/superato EMA200.

Per la SMA 200, il bot distingue la vicinanza (prezzo di chiusura entro la soglia configurata), il test intraday (massimo/minimo giornaliero nella fascia della media), il possibile rimbalzo (test intraday, chiusura sopra SMA200 e candela positiva) e il recupero dal basso. Il possibile rimbalzo è un'indicazione preliminare, non una conferma tecnica.
- Golden Cross confermata: EMA50 era sotto o uguale a EMA200 il giorno precedente e chiude sopra oggi.

I segnali vengono valutati su dati daily disponibili al momento della scansione. La conferma usa la candela giornaliera più recente fornita da Yahoo Finance.

## 5. Stato e notifiche duplicate

`state.json` registra le soglie già notificate e viene salvato nel repository dal workflow, così da evitare ripetizioni ad ogni scansione. Il repository deve restare scrivibile dal workflow.

## 6. Esecuzione locale facoltativa

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="..."
export TELEGRAM_CHAT_ID="..."
python bot.py
```

## 7. Miglioramenti consigliati

Per una versione più robusta: provider con API ufficiale e copertura documentata, universo filtrato per azioni ordinarie, retry/backoff, database persistente e monitoraggio degli errori. Nessun indicatore tecnico garantisce un rialzo: usare gli alert come shortlist da verificare.
