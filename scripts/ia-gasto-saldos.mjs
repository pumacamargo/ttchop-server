#!/usr/bin/env node
// Muestrea los SALDOS de ElevenLabs y kie.ai y los anota en el libro de gasto.
//
// POR QUE EXISTE
// El pipeline anota CADA llamada (pipeline/iaGasto.js), pero un script ad-hoc que pegue
// directo a `api.kie.ai` no pasa por ahi. Los saldos son a nivel CUENTA: restando el saldo
// de dos muestras queda el gasto REAL del intervalo, pase por donde pase. Es la red de
// seguridad del libro.
//
// QUE MIDE
//   kie.ai      GET https://api.kie.ai/api/v1/chat/credit         -> creditos restantes
//   ElevenLabs  GET https://api.elevenlabs.io/v1/user/subscription -> character_count / limit
//
// Corre en vps-projects (las llaves viven en ttchop-server/.env). Sin LLM, sin secretos:
// lee las llaves del .env y NUNCA las imprime.
//
// USO:  node scripts/ia-gasto-saldos.mjs
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { registrarGasto } from '../pipeline/iaGasto.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(__dirname, '..');
const envTxt = fs.readFileSync(path.join(REPO, '.env'), 'utf8');
for (const ln of envTxt.split('\n')) {
  const m = ln.match(/^\s*([A-Za-z0-9_]+)\s*=\s*(.*?)\s*$/);
  if (m && m[2] && !process.env[m[1]]) process.env[m[1]] = m[2].replace(/^["']|["']$/g, '');
}

async function kieCreditos() {
  const res = await fetch('https://api.kie.ai/api/v1/chat/credit', {
    headers: { Authorization: `Bearer ${process.env.KIEAI_API_KEY}` },
  });
  const data = await res.json();
  if (!res.ok || data.code !== 200) throw new Error(`kie.ai credit ${res.status}`);
  return data.data; // creditos restantes (numero)
}

async function elevenCuenta() {
  const res = await fetch('https://api.elevenlabs.io/v1/user/subscription', {
    headers: { 'xi-api-key': process.env.ELEVENLABS_API_KEY },
  });
  if (!res.ok) throw new Error(`elevenlabs subscription ${res.status}`);
  const data = await res.json();
  return { character_count: data.character_count, character_limit: data.character_limit };
}

let ok = 0;
try {
  const creditos = await kieCreditos();
  registrarGasto({
    servicio: 'kie.ai',
    operacion: 'saldo',
    modelo: null,
    unidades: creditos,
    unidad: 'creditos_restantes',
    costo_usd: null,
    fuente: 'chat/credit',
  });
  console.log(`kie.ai creditos_restantes=${creditos}`);
  ok += 1;
} catch (error) {
  console.error(`kie.ai saldo: ${error.message}`);
}
try {
  const cuenta = await elevenCuenta();
  registrarGasto({
    servicio: 'elevenlabs',
    operacion: 'saldo',
    modelo: null,
    unidades: cuenta.character_count,
    unidad: 'caracteres_usados',
    costo_usd: null,
    fuente: 'user/subscription',
    caracteres_disponibles: (cuenta.character_limit || 0) - (cuenta.character_count || 0),
  });
  console.log(
    `elevenlabs caracteres_usados=${cuenta.character_count} de ${cuenta.character_limit}`,
  );
  ok += 1;
} catch (error) {
  console.error(`elevenlabs saldo: ${error.message}`);
}
console.log(`SALDOS_LISTO ok=${ok}/2`);
process.exitCode = ok === 2 ? 0 : 1;
