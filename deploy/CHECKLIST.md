# Launch checklist (option A: small server + Claude)

Things only you can do (accounts and payments), then I can do the rest.

1. [ ] **Claude credit**: console.anthropic.com → Billing → add credit (start with $10-20) and set a monthly limit.
2. [ ] **Server**: rent a VPS in Uzbekistan, Ubuntu 24.04, 2 vCPU / 4 GB RAM / 40 GB disk. Compare local hosts' prices.
3. [ ] **Domain**: buy one (e.g. a `.uz` name) and add an `A` record pointing to the server's IP address.
4. [ ] **SSH access**: when ordering, upload your SSH public key (or I can create one on this laptop and you paste it
       into the host's panel). Never send passwords in chat.
5. [ ] Tell me the server **IP** and the **domain**. I connect over SSH, install Docker, copy the project, set `.env`,
       start it, and check https://your-domain works end to end.

After launch: connect Payme/Click for real payments, and move invoices from $ to so'm/tenge.
