# WOODY LP Manager • pilot asistat

Oferta de test pentru administratori de proiecte MultiversX

> Îți putem pregăti gratuit o simulare pentru 7 zile, folosind datele LP pe care le furnizezi. Primești clasamentul, calculul recompenselor și o explicație a criteriilor. Tu păstrezi controlul fondurilor și verifici rezultatul înainte de orice distribuire. Dacă raportul îți este util, ai plăti 15 USD pentru următoarea campanie de până la 30 de zile, cu maximum două pool-uri?

Pentru validare, discutăm cu 5 administratori. Urmărim câți pot furniza date, câți acceptă demonstrația și câți confirmă prețul. Măsurăm timpul real de pregătire a fiecărui raport înainte să stabilim tariful. Nu solicităm chei private sau acces la portofel.

## Demo local cu date fictive

Din directorul pilot, cu Python 3.10+ sub Bash

```bash
python -m unittest
python lp_manager.py <(echo '{"project":"DEMO","start":"2026-12-24","end":"2026-12-25","pools":["A","B"],"excluded":["team"],"reward_units":{"DEMO":100}}') <(printf '%s\n' 'project,day,pool,wallet,usd_micros' 'DEMO,2026-12-24,A,alice,3000000' 'DEMO,2026-12-24,B,bob,1000000' 'DEMO,2026-12-24,A,left,5000000' 'DEMO,2026-12-25,A,alice,1000000' 'DEMO,2026-12-25,B,bob,1000000' 'DEMO,2026-12-25,B,team,9000000')
```

Alice primește 67 unități și Bob 33. Echipa este exclusă explicit. Portofelul left lipsește la final.

## Pregătirea datelor

Rulare cu fișiere proprii prin `python lp_manager.py config.json positions.csv`. Folosește un singur proiect per rulare. În CSV pune o poziție agregată pentru fiecare portofel, pool și zi UTC la aceeași oră. Valoarea este în milionimi de dolar. În JSON exprimă bugetele în unități minime întregi pentru fiecare activ. Rezultatul JSON folosește aceleași unități.

Calculul însumează valorile zilnice ale fiecărui participant prezent la final cu valoare pozitivă în cel puțin un pool. Fiecare zi are aceeași durată. Zilele cu mai multă lichiditate contribuie mai mult la total. Resturile se alocă după fracția cea mai mare, apoi alfabetic la egalitate.

Simulatorul cere cel puțin un rând pentru fiecare pool în fiecare zi. Nu detectează liste parțiale de holderi, ore greșite, adrese invalide sau evaluări eronate. Verifică manual sursa, acoperirea și lista de excluderi. Identificatorul proiectului filtrează datele, fără autentificare. Nu există conectare la blockchain, bot, facturare sau plăți.
