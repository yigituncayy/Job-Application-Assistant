# Setup guide

For a new computer, step by step. No programming is needed. Have ready: your CV as a PDF, and about 20 minutes.

## Before you start

1. On the GitHub page choose **Code > Download ZIP** and unpack it, for example to `C:\Job-Application-Assistant`.
2. Double-click **`setup.bat`**. If Windows shows a blue warning, choose *More info* and *Run anyway* only if you downloaded it from this repository.
3. If Python or Brave is missing, setup offers to install it. Type `Y`.

How the window works:

- Text in brackets is the current value. **ENTER keeps it** or skips the question.
- To give a file, drag it from its folder into the window and press ENTER.
- Passwords and keys stay invisible while you paste them. That is normal.
- You can close the window and run `setup.bat` again. Finished steps are kept.

## The seven steps

**1. Your details.** Name, contact, address, citizenship, the countries where you may work without a permit, and languages. Forms receive them exactly as typed.
Example: country code `+44`, phone `7700900123`, date of birth `1998-04-23`, languages `English native, German B1`.

**2. CV and documents.** Drag in your CV (PDF). A photo (JPG or PNG) and a cover letter (DOCX) are optional.

**3. AI keys.** An AI service writes the answers that are not simple facts. A key is your personal code for that service. One free key is enough to start; Groq is the easiest. More keys help when one reaches its daily limit.

| Service | Where to get it | How | A key looks like (made-up examples) |
|---|---|---|---|
| Groq | https://console.groq.com/keys | Create API Key | `gsk_a1B2c3D4e5F6...` |
| Google Gemini | https://aistudio.google.com/apikey | Create API key | `AIzaSyA1b2C3d4...` or `AQ.Ab1C2d3...` |
| NVIDIA | https://build.nvidia.com | Open a model, Get API Key | `nvapi-a1B2c3D4e5...` |
| OpenRouter | https://openrouter.ai/keys | Create Key | `sk-or-v1-0a1b2c3d...` |
| Cloudflare | https://dash.cloudflare.com/profile/api-tokens | Create Token, Workers AI template | `cfut_a1B2c3D4...` plus a 32-character account ID |
| Mistral | https://console.mistral.ai/api-keys | Create new key | letters and numbers |
| Cohere | https://dashboard.cohere.com/api-keys | Copy the Trial key | letters and numbers |
| Z.ai | https://z.ai/manage-apikey/apikey-list | Create API Key | `0a1b2c3d4e5f....A1b2C3d4` |

The author uses all of these except Mistral. Setup tests each key with one real question. Never share a key or put it in a file.

**4. Your experience.** If you agree, the text of your CV is sent to your AI service, which lists your jobs, education and skills. Check the list before you accept it: the program describes your work only from these records.

**5. Employer portal password.** Many employers ask for an account. Choose a **new** password of at least 12 characters with a small letter, a capital, a number and a symbol. Never use your e-mail or LinkedIn password. It is stored as plain text on your computer.

**6. Gmail (optional).** Lets the program read confirmation codes and employers' replies. It never changes your mail. Turn on 2-Step Verification, then create an app password at https://myaccount.google.com/apppasswords. It looks like `abcd efgh ijkl mnop`. Your normal Gmail password does not work here.

**7. Job search.** Type roles separated by commas, for example `system administrator, network engineer`, and pick regions by number, for example `1,3`. Then list words you do not want in a job title, and the yearly pay to ask for in your country. Keep "wait for your approval" on at first, so nothing is sent until you have looked at it.

## First run

Open **`start.bat`** and press `1` for LinkedIn jobs. A Brave window opens. Sign in to LinkedIn there once.

## If setup was already done

Running `setup.bat` again does not reset anything. It opens a menu, and nothing changes until you choose a step and type a new value. Before a file is replaced, a copy goes to `data\setup_backups\`, in a folder named after the date and time. To undo a change, copy the file back:

| File | Put it back in |
|---|---|
| `profile.json`, `career_knowledge.json` | `app\external\` |
| `my_settings.json` | the main folder |
| CV, photo | `assets\` |
| Cover letter | `assets\cover_letters\` |

API keys and the Gmail password are not in these copies. A new one replaces the old one.

## If something goes wrong

| You see | Do this |
|---|---|
| Python was not found | Install it from https://www.python.org/downloads/, tick *Add Python to PATH*, run `setup.bat` again |
| The provider refused this key | Copy the whole key again, without spaces, or create a new one |
| Its limit is used up for now | The key is fine. Wait, or add a second service |
| This PDF holds no readable text | The CV is a scan. Export it from Word as a PDF |
| Google refused this address and app password | Use the 16-letter app password, not your normal one |
| Anything else | Run `setup.bat --check` to see which step is not ready |
