import fetch from 'node-fetch';

const MODEL = 'openai/gpt-4o-mini';
const BASE_URL = 'https://openrouter.ai/api/v1/chat/completions';

export async function callLLM({ system, user, model = MODEL, jsonMode = false }) {
  const res = await fetch(BASE_URL, {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${process.env.OPENROUTER_API_KEY}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      model,
      messages: [
        { role: 'system', content: system },
        { role: 'user', content: user },
      ],
      // Constrain decoding to a JSON object when the caller is going to parse one. This removes
      // the single most common failure mode of the ffmpeg-recipe prompt (see callLLMJson).
      ...(jsonMode ? { response_format: { type: 'json_object' } } : {}),
    }),
  });

  if (!res.ok) {
    const err = await res.text();
    throw new Error(`OpenRouter error ${res.status}: ${err.slice(0, 200)}`);
  }

  const data = await res.json();
  return data.choices[0].message.content;
}

// Scans for the first balanced {...} or [...] value, respecting string contents (so braces
// inside quoted strings don't throw off the depth count). Unlike a greedy "first { to last }"
// regex, this stops at the END of the first complete value instead of spanning into whatever
// comes after it.
function extractFirstJsonValue(text) {
  const start = text.search(/[{[]/);
  if (start === -1) return null;
  const open = text[start];
  const close = open === '{' ? '}' : ']';
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = start; i < text.length; i++) {
    const ch = text[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === '"') inString = false;
      continue;
    }
    if (ch === '"') { inString = true; continue; }
    if (ch === open) depth++;
    else if (ch === close && --depth === 0) return text.slice(start, i + 1);
  }
  return null;
}

// "5.146147180107526 - 1.0" -> 4.146147180107526. Only a NUMBER <op> NUMBER run is touched, and
// never inside a quoted string, so a valid document comes out byte-identical. Runs ONLY after a
// strict JSON.parse has already failed, so it can never corrupt a document that parses.
const ARITHMETIC_RE =
  /(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*([-+*/])\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)/g;

function evaluatePair(a, op, b) {
  const x = parseFloat(a);
  const y = parseFloat(b);
  let v;
  if (op === '+') v = x + y;
  else if (op === '-') v = x - y;
  else if (op === '*') v = x * y;
  else v = y === 0 ? NaN : x / y;
  if (!Number.isFinite(v)) return null;
  // String(v) is the shortest decimal that round-trips the double, so the repaired value is
  // exactly what the expression means (no rounding artifacts in trim offsets).
  return String(v);
}

export function repairJsonArithmetic(text) {
  const replace = (m, a, op, b) => {
    const r = evaluatePair(a, op, b);
    return r === null ? m : r;
  };
  let out = '';
  let code = '';
  let str = '';
  let inString = false;
  let escaped = false;
  const flushCode = () => { if (code) { out += code.replace(ARITHMETIC_RE, replace); code = ''; } };
  const flushStr = () => { if (str) { out += str; str = ''; } };
  for (const ch of text) {
    if (inString) {
      str += ch;
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === '"') { inString = false; flushStr(); }
    } else if (ch === '"') {
      flushCode();
      inString = true;
      str = '"';
    } else {
      code += ch;
    }
  }
  flushCode();
  flushStr();
  return out;
}

export async function callLLMJson({ system, user, model = MODEL, retries = 1 }) {
  let lastError = null;
  let lastRaw = '';
  let prompt = user;
  for (let attempt = 0; attempt <= retries; attempt++) {
    const raw = await callLLM({ system, user: prompt, model, jsonMode: true });
    lastRaw = raw;
    // Strip code fences first
    const cleaned = raw.replace(/^```(?:json)?\n?/i, '').replace(/```\s*$/i, '').trim();
    // Root cause of render_mv0198il (TTC-36, 2026-10-09): o4-mini sometimes appends a second
    // JSON-like block or trailing prose after the real object. The old "first { to last }"
    // regex greedily spanned across both, producing a concatenated string that failed with
    // "Unexpected non-whitespace character after JSON". Extract only the first balanced value.
    const extracted = extractFirstJsonValue(cleaned);
    const candidate = extracted ?? cleaned;
    try {
      return JSON.parse(candidate);
    } catch (e) {
      lastError = e;
      // Root cause of render_mwvj3qzd / render_mwxd9vxi (2026-11-25/26): the recipe LLM now and
      // then writes a bare arithmetic expression into a numeric slot
      // ("trimStart": 5.146147180107526 - 1.0). That is not valid JSON and used to abort the
      // whole render. Evaluate the expression instead of losing the job.
      const repaired = repairJsonArithmetic(candidate);
      if (repaired !== candidate) {
        try {
          return JSON.parse(repaired);
        } catch (e2) {
          lastError = e2;
        }
      }
      if (attempt < retries) {
        prompt = `${user}\n\nYour previous reply was not valid JSON (${e.message}). Reply with ONLY the JSON object: no prose, no code fences, and every numeric value already computed — never an expression like "1.5 - 0.5".`;
      }
    }
  }
  throw new Error(
    `callLLMJson: ${lastError.message} — raw LLM response (first 500 chars): ${lastRaw.slice(0, 500)}`
  );
}
