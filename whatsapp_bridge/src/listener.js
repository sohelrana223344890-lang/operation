import { spawn } from 'node:child_process';
import { chmod, mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';
import makeWASocket, {
  DisconnectReason,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';
import dotenv from 'dotenv';
import pino from 'pino';
import QRCode from 'qrcode';
import qrcode from 'qrcode-terminal';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const PROJECT_DIR = path.resolve(SCRIPT_DIR, '../..');
const BOT_DIR = path.join(PROJECT_DIR, 'bot');
const BOT_ENV_PATH = path.join(BOT_DIR, '.env');
const RUNTIME_DIR = path.join(PROJECT_DIR, 'runtime');
const QR_IMAGE_PATH = path.join(RUNTIME_DIR, 'whatsapp-qr.png');
const BRIDGE_STATUS_PATH = path.join(RUNTIME_DIR, 'whatsapp-status.json');

if (existsSync(BOT_ENV_PATH)) {
  dotenv.config({ path: BOT_ENV_PATH });
} else if (!process.env.BOT_TOKEN?.trim()) {
  throw new Error(`Bot environment file not found: ${BOT_ENV_PATH}`);
}

const selectedGroupId = process.env.WHATSAPP_GROUP_ID?.trim() ?? '';
const configuredBlGroup = process.env.GROUP_GPI_BL_OPS_CTG?.trim() ?? '';
const configuredMetroGroup =
  process.env.GROUP_GPI_METRO_OPERATION?.trim() ?? '';
const configuredDailyActivitiesGroup =
  process.env.GROUP_DAILY_ACTIVITIES?.trim() ?? '';
const configuredRechargeGroup =
  process.env.GROUP_EM_TOKEN_POIN?.trim() || 'EM_Token_poin';
let blGroupId = configuredBlGroup.includes('@g.us') ? configuredBlGroup : '';
let metroGroupId = configuredMetroGroup.includes('@g.us')
  ? configuredMetroGroup
  : '';
let dailyActivitiesGroupId = configuredDailyActivitiesGroup.includes('@g.us')
  ? configuredDailyActivitiesGroup
  : '';
let rechargeGroupId = configuredRechargeGroup.includes('@g.us')
  ? configuredRechargeGroup
  : '';
const configuredDatabasePath =
  process.env.DATABASE_PATH?.trim() || path.join(BOT_DIR, 'data/operation.db');
const resolvedDatabasePath = path.isAbsolute(configuredDatabasePath)
  ? configuredDatabasePath
  : path.resolve(BOT_DIR, configuredDatabasePath);
const ATTENDANCE_GROUP_PATH = path.join(
  path.dirname(resolvedDatabasePath),
  'whatsapp-attendance-group.json',
);
const configuredSessionDir = process.env.WHATSAPP_SESSION_DIR?.trim();
const SESSION_DIR =
  configuredSessionDir || path.join(SCRIPT_DIR, '../.session');
const preferredPython = process.env.PYTHON_EXECUTABLE?.trim();
const venvPython = path.join(
  BOT_DIR,
  '.venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python',
);
const pythonExecutable = preferredPython || (existsSync(venvPython) ? venvPython : 'python3');
const authDirectory = path.resolve(SESSION_DIR);
const logger = pino({ level: 'silent' });
let reconnectTimer;
let reconnectDelayMs = 1000;
let stopping = false;
let activeSocket;
let stateUpdate = Promise.resolve();

if (preferredPython && !existsSync(preferredPython)) {
  throw new Error(`PYTHON_EXECUTABLE does not exist: ${preferredPython}`);
}

const extractText = (message) => {
  let content = message;
  while (content?.ephemeralMessage?.message) {
    content = content.ephemeralMessage.message;
  }
  return (
    content?.conversation ??
    content?.extendedTextMessage?.text ??
    content?.imageMessage?.caption ??
    content?.videoMessage?.caption ??
    content?.documentMessage?.caption ??
    null
  );
};

// reply করা মেসেজের লেখা (না থাকলে ফাঁকা)
const extractQuotedText = (message) => {
  let content = message;
  while (content?.ephemeralMessage?.message) {
    content = content.ephemeralMessage.message;
  }
  const context =
    content?.extendedTextMessage?.contextInfo ??
    content?.imageMessage?.contextInfo ??
    content?.videoMessage?.contextInfo ??
    content?.documentMessage?.contextInfo;
  return extractText(context?.quotedMessage) ?? '';
};

const writeBridgeStatus = async (status, qrGeneratedAt) => {
  const state = {
    status,
    updated_at: Date.now() / 1000,
    ...(qrGeneratedAt === undefined ? {} : { qr_generated_at: qrGeneratedAt }),
  };
  const temporaryPath = `${BRIDGE_STATUS_PATH}.${process.pid}.tmp`;
  await writeFile(temporaryPath, JSON.stringify(state), {
    encoding: 'utf8',
    mode: 0o600,
  });
  await rename(temporaryPath, BRIDGE_STATUS_PATH);
};

const queueStateUpdate = (operation) => {
  stateUpdate = stateUpdate
    .then(operation)
    .catch((error) => {
      console.error('WhatsApp connection state update failed:', error);
    });
};

const saveQrForTelegram = async (qrData) => {
  await mkdir(RUNTIME_DIR, { recursive: true });
  const qrGeneratedAt = Date.now() / 1000;
  const temporaryPath = `${QR_IMAGE_PATH}.${process.pid}.tmp`;
  const image = await QRCode.toBuffer(qrData, {
    errorCorrectionLevel: 'M',
    margin: 4,
    width: 512,
  });
  await writeFile(temporaryPath, image, { mode: 0o600 });
  await rename(temporaryPath, QR_IMAGE_PATH);
  await writeBridgeStatus('qr', qrGeneratedAt);
  console.log('WhatsApp QR is available to the Master Admin in Telegram.');
};

const clearQrAndSetStatus = async (status) => {
  await rm(QR_IMAGE_PATH, { force: true });
  await writeBridgeStatus(status);
};

const messageTimestamp = (message) => {
  const rawTimestamp = message.messageTimestamp;
  const seconds =
    rawTimestamp && typeof rawTimestamp.toNumber === 'function'
      ? rawTimestamp.toNumber()
      : Number(rawTimestamp);
  return Number.isFinite(seconds) && seconds > 0
    ? new Date(seconds * 1000).toISOString()
    : new Date().toISOString();
};

const runPythonWorker = (payload, moduleName = 'app.tt_worker') =>
  new Promise((resolve, reject) => {
    const child = spawn(pythonExecutable, ['-m', moduleName], {
      cwd: BOT_DIR,
      env: process.env,
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    let stdout = '';
    let stderr = '';

    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      stdout += chunk;
    });
    child.stderr.on('data', (chunk) => {
      stderr += chunk;
    });
    child.once('error', reject);
    child.once('close', (code) => {
      if (code !== 0) {
        reject(
          new Error(
            `${moduleName} exited with code ${code}: ${stderr.trim() || stdout.trim()}`,
          ),
        );
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch (error) {
        reject(new Error(`TT worker returned invalid JSON: ${error.message}`));
      }
    });
    child.stdin.end(JSON.stringify(payload));
  });

const phoneFromParticipant = (participant) => {
  const phoneJid =
    participant.phoneNumber ||
    (participant.id?.endsWith('@s.whatsapp.net') ? participant.id : '');
  const phone = phoneJid.split('@')[0].split(':')[0].replace(/\D/g, '');
  return phone || '';
};

const participantId = (participant) =>
  participant.id || participant.phoneNumber || '';

const participantRecord = async (participant, socket, fallbackName) => {
  const whatsappId = participantId(participant);
  if (!whatsappId) {
    return null;
  }
  const mobile = phoneFromParticipant(participant);
  const name =
    fallbackName ||
    participant.name ||
    participant.notify ||
    participant.verifiedName ||
    mobile ||
    whatsappId;
  let photoBase64;
  try {
    const imageUrl = await socket.profilePictureUrl(whatsappId, 'image');
    if (imageUrl) {
      const response = await fetch(imageUrl, {
        signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) {
        throw new Error(`Profile photo returned HTTP ${response.status}`);
      }
      const contentType = response.headers.get('content-type') || '';
      const contentLength = Number(response.headers.get('content-length') || 0);
      if (!contentType.startsWith('image/') || contentLength > 5 * 1024 * 1024) {
        throw new Error('Profile photo is not a supported image or exceeds 5 MB');
      }
      const image = Buffer.from(await response.arrayBuffer());
      if (image.length > 5 * 1024 * 1024) {
        throw new Error('Profile photo exceeds 5 MB');
      }
      photoBase64 = image.toString('base64');
    }
  } catch (error) {
    console.warn(
      `WhatsApp profile photo unavailable for ${whatsappId}: ${error.message}`,
    );
  }
  return {
    whatsapp_id: whatsappId,
    name,
    mobile,
    ...(photoBase64 ? { photo_base64: photoBase64 } : {}),
  };

};

const normalizeGroupSubject = (subject) =>
  subject.toLowerCase().replace(/[^a-z0-9]/g, '');

const saveEmployeeRecords = async (employees) => {
  if (!employees.length) {
    return;
  }
  const result = await runPythonWorker(
    { employees },
    'app.employee_sync_worker',
  );
  console.log(
    `GROUP_DAILY_ACTIVITIES employee records synced: ${result.employee_ids.length}`,
  );
};

const syncDailyActivitiesGroup = async (socket, groupId) => {
  const metadata = await socket.groupMetadata(groupId);
  const participants = metadata.participants || [];
  const employees = [];
  for (const participant of participants) {
    const record = await participantRecord(participant, socket);
    if (record) {
      employees.push(record);
    }
  }
  await saveEmployeeRecords(employees);
  return new Set(participants.map(participantId).filter(Boolean));
};

const printParticipatingGroups = async (socket) => {
  const groups = await socket.groupFetchAllParticipating();
  const entries = Object.values(groups)
    .map((group) => ({ id: group.id, subject: group.subject || '(নাম নেই)' }))
    .filter((group) => group.id)
    .sort((left, right) => left.subject.localeCompare(right.subject));

  console.log('\nআপনি যে WhatsApp গ্রুপগুলোতে আছেন:');
  for (const group of entries) {
    console.log(`- ${group.subject} | ${group.id}`);
  }

  if (!selectedGroupId && !configuredBlGroup && !configuredMetroGroup) {
    console.log(
      '\nBL ও Metro TT group-এর ID/name bot/.env-এর GROUP_GPI_BL_OPS_CTG এবং GROUP_GPI_METRO_OPERATION-এ বসান।',
    );
  }

  if (selectedGroupId) {
    const selectedGroup = entries.find((group) => group.id === selectedGroupId);
    if (!selectedGroup) {
      console.error(
        `Configured WHATSAPP_GROUP_ID আপনার joined group list-এ নেই: ${selectedGroupId}`,
      );
    } else {
      console.log(`\nLegacy TT group: ${selectedGroup.subject}`);
    }
  }
  if (configuredDailyActivitiesGroup) {
    const dailyGroup = entries.find(
      (group) =>
        group.id === configuredDailyActivitiesGroup ||
        group.subject.toLowerCase() ===
          configuredDailyActivitiesGroup.toLowerCase(),
    );
    if (!dailyGroup) {
      console.error(
        `GROUP_DAILY_ACTIVITIES group not found in joined groups: ${configuredDailyActivitiesGroup}`,
      );
    } else {
      dailyActivitiesGroupId = dailyGroup.id;
      console.log(
        `\nEmployee roster and attendance group: ${dailyGroup.subject}`,
      );
    }
    const rechargeGroup = entries.find(
      (group) =>
        group.id === configuredRechargeGroup ||
        normalizeGroupSubject(group.subject) ===
          normalizeGroupSubject(configuredRechargeGroup),
    );
    if (rechargeGroup) {
      rechargeGroupId = rechargeGroup.id;
      console.log(`\nEM recharge tracking group: ${rechargeGroup.subject}`);
    } else {
      console.error(
        `EM recharge group not found in joined groups: ${configuredRechargeGroup}`,
      );
    }
  }
  for (const [label, configured, setGroupId] of [
    ['BL TT/Sending', configuredBlGroup, (id) => { blGroupId = id; }],
    ['Metro TT', configuredMetroGroup, (id) => { metroGroupId = id; }],
  ]) {
    if (!configured) {
      continue;
    }
    const group = entries.find(
      (entry) =>
        entry.id === configured ||
        entry.subject.toLowerCase() === configured.toLowerCase(),
    );
    if (!group) {
      console.error(`${label} group not found in joined groups: ${configured}`);
      continue;
    }
    setGroupId(group.id);
    console.log(`${label} group: ${group.subject}`);
  }
  return new Map(entries.map((group) => [group.id, group.subject]));
};

const processIncomingMessage = async (message, groupSubjects, socket) => {
  const chatId = message.key?.remoteJid;
  if (
    !chatId ||
    message.key?.fromMe ||
    !message.key?.id
  ) {
    return;
  }

  let attendanceGroupId = '';
  try {
    const attendanceConfig = JSON.parse(
      await readFile(ATTENDANCE_GROUP_PATH, 'utf8'),
    );
    attendanceGroupId =
      typeof attendanceConfig.group_id === 'string'
        ? attendanceConfig.group_id.trim()
        : '';
  } catch (error) {
    if (error.code !== 'ENOENT') {
      throw error;
    }
  }
  const isBlGroup = Boolean(blGroupId && chatId === blGroupId);
  const isMetroGroup = Boolean(metroGroupId && chatId === metroGroupId);
  const isLegacyTtGroup = Boolean(selectedGroupId && chatId === selectedGroupId);
  const isDailyActivitiesGroup = Boolean(
    dailyActivitiesGroupId && chatId === dailyActivitiesGroupId,
  );
  const isRechargeGroup = Boolean(rechargeGroupId && chatId === rechargeGroupId);
  const isGroup = chatId.endsWith('@g.us');
  const isDirect = !isGroup && !chatId.endsWith('@broadcast');
  const isAttendanceGroup =
    isDailyActivitiesGroup ||
    Boolean(attendanceGroupId && chatId === attendanceGroupId);
  if (!isGroup && !isDirect) {
    return;
  }

  const text = extractText(message.message);
  if (!text) {
    return;
  }
  const siteCodePattern =
    /\b(?:CTG[A-Z0-9_-]*\d+|CG[A-Z]{2,12}[A-Z0-9_-]*\d+)\b/i;
  const operationalText =
    /\b(?:TT|PGR|PGA|trouble\s*ticket|team|send|site|fault|problem|down|off|issue|attendance|present|recharge|token|top[\s-]*up)\b|(?:সাইট|টিম|পাঠান|সমস্যা|উপস্থিত|হাজির|রিচার্জ)/i;
  if (isDirect && !siteCodePattern.test(text) && !operationalText.test(text)) {
    return;
  }

  let groupName = groupSubjects.get(chatId);
  if (!groupName) {
    const metadata = isGroup ? await socket.groupMetadata(chatId) : null;
    groupName = metadata?.subject || message.pushName || chatId;
    groupSubjects.set(chatId, groupName);
  }
  const senderId = message.key.participant || message.pushName || 'unknown';
  if (isDailyActivitiesGroup) {
    const whatsappId = message.key.participant;
    if (whatsappId) {
      const participant = {
        id: whatsappId,
        ...(message.key.participantAlt
          ? { phoneNumber: message.key.participantAlt }
          : {}),
        notify: message.pushName,
      };
      const employee = syncedDailyParticipants.has(whatsappId)
        ? {
            whatsapp_id: whatsappId,
            name: message.pushName || senderId,
            mobile: phoneFromParticipant(participant),
          }
        : await participantRecord(
            participant,
            socket,
            message.pushName || senderId,
          );
      if (employee) {
        await saveEmployeeRecords([employee]);
        syncedDailyParticipants.add(whatsappId);
      }
    }
  }
  const payload = {
    text,
    quoted_text: extractQuotedText(message.message),
    source_chat_id: chatId,
    source_message_id: message.key.id,
    source_sender_id: senderId,
    source_sender_phone: message.key.participant
      ? phoneFromParticipant({
          id: message.key.participant,
          ...(message.key.participantAlt
            ? { phoneNumber: message.key.participantAlt }
            : {}),
        })
      : '',
    sender_name: message.pushName || senderId,
    source_group_name: groupName,
    received_at: messageTimestamp(message),
    source_group_role: isDailyActivitiesGroup
      ? 'daily'
      : isBlGroup
        ? 'bl'
        : isMetroGroup
          ? 'metro'
          : isLegacyTtGroup
            ? 'legacy'
            : isRechargeGroup
              ? 'recharge'
              : isAttendanceGroup
              ? 'attendance'
              : 'group',
    chat_type: isGroup ? 'group' : 'direct',
  };
  try {
    const result = await runPythonWorker(payload);
    if (result.status === 'notified') {
      console.log(
        `TT saved/notified: ${result.site_codes.join(', ')} (${result.admins_notified} Admin)`,
      );
    } else if (result.status === 'saved_without_admin_recipient') {
      console.error(
        `TT saved but no Telegram Admin recipient is registered: ${result.site_codes.join(', ')}`,
      );
    } else if (result.status === 'notification_failed') {
      console.error(
        `TT saved but Telegram notification failed for ${result.failed_recipients} recipient(s).`,
      );
    } else if (result.status === 'sending') {
      console.log(
        `BL Sending tracked: ${result.matched} TT matched (${result.site_codes.join(', ') || 'aggregate only'}).`,
      );
    } else if (result.status === 'activity_saved') {
      console.log(
        `Daily Activity tracked: ${result.site_codes.join(', ') || 'no site code'}; completed=${result.completed}`,
      );
    } else if (result.status === 'duplicate') {
      console.log('Duplicate WhatsApp message ignored by TT database.');
    }
  } catch (error) {
    console.error('TT WhatsApp message process করা যায়নি:', error);
  }
  if (
    isAttendanceGroup &&
    /\b(?:attendance|present|absent)\b|(?:উপস্থিত|হাজির|অনুপস্থিত)/i.test(text)
  ) {
    const result = await runPythonWorker(payload, 'app.attendance_worker');
    if (result.status === 'saved') {
      console.log(`Attendance saved from WhatsApp: ${result.employees.join(', ')}`);
    } else if (result.status === 'duplicate') {
      console.log('WhatsApp attendance was already recorded for today.');
    }
  }
};

const scheduleReconnect = (immediate = false) => {
  if (stopping || reconnectTimer) {
    return;
  }
  const delay = immediate ? 0 : reconnectDelayMs;
  if (!immediate) {
    reconnectDelayMs = Math.min(reconnectDelayMs * 2, 30000);
  }
  if (delay > 0) {
    console.log(`WhatsApp reconnect হবে ${Math.ceil(delay / 1000)} সেকেন্ড পরে...`);
  }
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined;
    connect().catch((error) => {
      console.error('WhatsApp connection setup failed:', error);
      queueStateUpdate(() => clearQrAndSetStatus('disconnected'));
      scheduleReconnect();
    });
  }, delay);
};

const connect = async () => {
  queueStateUpdate(() => clearQrAndSetStatus('starting'));
  const { state, saveCreds } = await useMultiFileAuthState(authDirectory);
  // পুরনো protocol version হলে স্ক্যানের পরেও কানেক্ট হয় না
  let version;
  try {
    ({ version } = await fetchLatestBaileysVersion());
  } catch (error) {
    console.warn(`WhatsApp version lookup failed: ${error.message}`);
  }
  const socket = makeWASocket({
    ...(version ? { version } : {}),
    auth: state,
    logger,
    printQRInTerminal: false,
    syncFullHistory: false,
    markOnlineOnConnect: false,
  });
  activeSocket = socket;
  let groupSubjects = new Map();
  let syncedDailyParticipants = new Set();
  let groupListShown = false;
  const incomingQueues = new Map();

  socket.ev.on('creds.update', saveCreds);
  socket.ev.on('connection.update', (update) => {
    if (update.qr) {
      // Server log-এ QR ছাপানো হয় না: log দেখতে পেলে যে কেউ device link করতে পারত।
      if (process.env.RENDER === 'true') {
        console.log('New WhatsApp QR ready. Telegram bot-এ /whatsappconnect দিন।');
      } else {
        console.log('\nWhatsApp-এ scan করার জন্য QR কোড:');
        console.log('OPERATION_QR_OUTPUT_BEGIN');
        qrcode.generate(update.qr, { small: true });
        console.log('OPERATION_QR_OUTPUT_END');
      }
      queueStateUpdate(() => saveQrForTelegram(update.qr));
    }

    if (update.connection === 'open') {
      reconnectDelayMs = 1000;
      queueStateUpdate(() => clearQrAndSetStatus('connected'));
      console.log('WhatsApp connected (listen-only).');
      if (!groupListShown) {
        groupListShown = true;
        printParticipatingGroups(socket)
          .then((groups) => {
            groupSubjects = groups;
            if (dailyActivitiesGroupId) {
              return syncDailyActivitiesGroup(socket, dailyActivitiesGroupId)
                .then((participantIds) => {
                  syncedDailyParticipants = participantIds;
                });
            }
            return undefined;
          })
          .catch((error) => {
            console.error('WhatsApp group list পাওয়া যায়নি:', error);
          });
      }
    }

    if (update.connection === 'close') {
      const statusCode = update.lastDisconnect?.error?.output?.statusCode;
      const restartRequired = statusCode === DisconnectReason.restartRequired;
      queueStateUpdate(() =>
        clearQrAndSetStatus(
          statusCode === DisconnectReason.loggedOut
            ? 'logged_out'
            : restartRequired
              ? 'starting'
              : 'disconnected',
        ),
      );
      if (statusCode === DisconnectReason.loggedOut) {
        console.error('WhatsApp session logged out. পুরনো session সরিয়ে নতুন QR তৈরি হচ্ছে।');
        rename(authDirectory, `${authDirectory}.logged-out-${Date.now()}`)
          .then(() => mkdir(authDirectory, { recursive: true, mode: 0o700 }))
          .then(scheduleReconnect)
          .catch((error) => console.error('Session reset করা যায়নি:', error));
        return;
      }
      scheduleReconnect(restartRequired);
    }
  });

  socket.ev.on('messages.upsert', ({ messages, type }) => {
    if (type !== 'notify') {
      return;
    }
    for (const message of messages) {
      const chatId = message.key?.remoteJid;
      if (!chatId) {
        continue;
      }
      const previous = incomingQueues.get(chatId) || Promise.resolve();
      const current = previous
        .then(() => processIncomingMessage(message, groupSubjects, socket))
        .catch((error) => {
          console.error('Incoming WhatsApp message process করা যায়নি:', error);
        });
      incomingQueues.set(chatId, current);
      current.then(() => {
        if (incomingQueues.get(chatId) === current) {
          incomingQueues.delete(chatId);
        }
      });
    }
  });
};

await mkdir(authDirectory, { recursive: true, mode: 0o700 });
await mkdir(RUNTIME_DIR, { recursive: true });
await clearQrAndSetStatus('starting');
if (process.platform !== 'win32') {
  await chmod(authDirectory, 0o700);
}
console.log('WhatsApp listener starting. এটি কোনো WhatsApp message পাঠায় না।');
if (!selectedGroupId && !configuredBlGroup && !configuredMetroGroup) {
  console.log(
    'BL/Metro group configuration না থাকলে bot/.env-এ GROUP_GPI_BL_OPS_CTG ও GROUP_GPI_METRO_OPERATION দিন।',
  );
}
connect().catch((error) => {
  console.error('WhatsApp connection setup failed:', error);
  queueStateUpdate(() => clearQrAndSetStatus('disconnected'));
  scheduleReconnect();
});

const shutdown = () => {
  stopping = true;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
  }
  console.log('\nListener বন্ধ করা হচ্ছে; saved WhatsApp session রাখা হবে।');
  if (activeSocket) {
    activeSocket
      .end(undefined)
      .then(() => process.exit(0))
      .catch((error) => {
        console.error('WhatsApp socket বন্ধ করা যায়নি:', error);
        process.exit(1);
      });
    return;
  }
  process.exit(0);
};

process.once('SIGINT', shutdown);
process.once('SIGTERM', shutdown);
