# Replica skill (qisqa qo'llanma)

Manba: qollanma-job6.pdf (@azizbek.tech, 2026-11-30). Repo: https://github.com/Jakeschincariol/replica-skill (MIT, 11 skill). O'rnatilmagan, tekshirilmagan.

## Kerak
Claude Code (pullik tarif), Python 3.8+. Murakkab app haftalab ish.

## O'rnatish (avval tekshiruv!)
1. Tekshirish: "Read every file in the repo without installing or running anything. Tell me about anything that runs commands, uses the network or changes files outside my project."
2. Plugin: `/plugin marketplace add Jakeschincariol/replica-skill` → `/plugin install replica-skill@replica-skill` (buyruqlar `/replica-skill:replica-recon` ko'rinishida).

## Skill'lar (tartib bilan, natija `replica/` papkada)
| Skill | Vazifa |
|---|---|
| recon | ekranlar, user yo'li, ma'lumotlar tuzilishi |
| architect | stack, DB, API rejasi |
| design | rang, shrift, oraliqlar (o'z assetlaringiz) |
| build | ekranma-ekran yig'ish |
| backend | login, DB, to'lov, integratsiya |
| test | har yo'lni bosib bug qidirish |
| diff | original bilan solishtirish |
| entrepreneur | real review'lar → norozilik + 3 tuzatish (har iqtibos linkli) |
| brand | yangi nom, rang, matn |
| launch | landing, narx, App Store tavsifi |
| deploy | domenga chiqarish |

## Promptlar
- recon: `Reverse-engineer <URL>. Cover only this core flow: <flow>. Use public pages and my own account only.`
- architect: `Plan the stack, database and API from replica/recon.md. Keep it simple for one developer.`
- design: `Build design tokens from replica/screens/, using my own icons, font and colours.`
- build: `Build the core flow end to end first, then run it and show me.`
- backend: `Add sign up and the database for that flow. Ask me before adding any paid service.`
- test: `Test every flow in the recon map and fix the serious bugs.`
- diff: `Compare my version with the original and list what is missing.`
- entrepreneur: `Read public reviews of <app>, rank what users dislike, link every quote, propose three fixes.`
- brand: `Give my version its own name, colours and texts, then check nothing of the original is left.`
- launch: `Write the landing page for my version.`
- deploy: `Run the checks and show me the deploy steps. Do not publish until I say go.`

## Eslatma
Kod, logo, matn ko'chirilmaydi, faqat funksiya qayta yoziladi. Mukammal klon kafolati yo'q. Sotishdan oldin trademark va shartlarni tekshiring.

Axon uchun foydalisi: `entrepreneur` (raqobatchilar review'lari).
