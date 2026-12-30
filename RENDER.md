# Render Deploy (বাংলা)

1. ফোল্ডারটা **Private** GitHub repo-তে push করুন (ভিতরে site database আর চাবির তথ্য আছে, তাই public করবেন না)।
2. Render → New → Blueprint → repo বাছুন। `render.yaml` নিজে সব সেট করবে। Disk-এর জন্য paid (starter) plan লাগে।
3. নিচের মানগুলো দিন, তারপর Apply।
4. Log-এ `Site database loaded: ... rows` আর `starting long polling` দেখলে বট চালু। `https://<আপনার-service>.onrender.com/health` খুললে OK আসবে।

## .env-এ কী লাগবে (Render → service → Environment)
| নাম | কী বসাবেন |
|---|---|
| BOT_TOKEN | @BotFather থেকে পাওয়া token (বাধ্যতামূলক) |
| ADMIN_EMPLOYEE_IDS | প্রথম admin-দের ID, কমা দিয়ে। যেমন ADMIN01,ADMIN02 (প্রথমবার না দিলে কেউ ঢুকতে পারবে না) |
| ADMIN_PASSWORD | Admin পাসওয়ার্ড (বাধ্যতামূলক) |
| EMPLOYEE_PASSWORD | Employee পাসওয়ার্ড, অ্যাপের PIN-ও এটাই (বাধ্যতামূলক) |
| MASTER_ADMIN_PASSWORD | Master পাসওয়ার্ড (বাধ্যতামূলক, বাকি দুটোর থেকে আলাদা) |
| GEMINI_API_KEY | Google AI Studio-র key; ফাঁকা থাকলে সহজ keyword নিয়মে ট্র্যাক হবে |
| GROUP_GPI_METRO_OPERATION | Metro গ্রুপের নাম বা ID (…@g.us) |
| GROUP_GPI_BL_OPS_CTG | BL Ops গ্রুপের নাম বা ID |
| GROUP_DAILY_ACTIVITIES | Daily Activity গ্রুপের নাম বা ID (Employee প্রোফাইল এখান থেকে আসে) |
| GROUP_EM_TOKEN_POIN | Recharge গ্রুপ (ঐচ্ছিক) |
| SLA_HOURS | কয় ঘণ্টায় কাজ শেষ না হলে SLA fail, যেমন 4 |

| GEMINI_MODEL | `render.yaml`-এ সেট করা আছে (gemini-2.5-flash-lite), দরকার হলে বদলান |
| OSRM_URL | ঐচ্ছিক। ফাঁকা রাখলে রাস্তার ETA চালু; `off` দিলে লোকেশন বাইরের server-এ যায় না |

DATABASE_PATH, WHATSAPP_SESSION_DIR, PYTHON_EXECUTABLE `render.yaml`-এ সেট করা আছে, বদলাবেন না।

## Deploy fail হলে
| Log-এ যা দেখবেন | কারণ ও সমাধান |
|---|---|
| Required environment variables are missing | উপরের বাধ্যতামূলক মান বসানো হয়নি |
| Unauthorized (Telegram) | BOT_TOKEN ভুল |
| terminated by other getUpdates request | একই token দিয়ে অন্য জায়গায় (PC/পুরনো worker) বট চলছে; সেটা বন্ধ করুন |
| data_seed ... not found | GitHub-এ xlsx ওঠেনি; `bot/data_seed/site_database.xlsx` আছে কিনা দেখুন |
| Permission denied /var/data | Disk যোগ হয়নি |
| npm ci / pip install error | Build log-এর শেষ ২০ লাইন পাঠান |

**পুরনো `operation` worker service থাকলে আগে suspend/delete করুন।** Render service type বদলাতে পারে না।

## জরুরি
- Database প্রথমবার repo থেকে disk-এ কপি হয়। এরপর repo-তে নতুন xlsx দিলে বদলাবে না; বটে Master Admin → Excel আপলোড ব্যবহার করুন।
- APK: GitHub → Settings → Secrets → Actions-এ `OPERATION_API_BASE_URL` = `https://<service>.onrender.com/` (শেষে / সহ), তারপর Actions → Android APK → Run workflow → Artifacts থেকে OPERATION-APK নামান।
