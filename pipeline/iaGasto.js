// Libro local del gasto de IA que NO mide Hermes: ElevenLabs (voz) y kie.ai (imagen/video).
//
// POR QUE EXISTE
// El gasto de tokens de Hermes se mide en sus DBs (`scripts/costo-ia-check.py`), pero
// ElevenLabs y kie.ai no se median en NINGUN lado — son las dos fugas invisibles.
// Este modulo es el punto unico donde los dos modulos del pipeline que gastan de verdad
// (`pipeline/elevenlabs.js` y `pipeline/kieai.js`) anotan lo que gastaron: una linea
// JSON por llamada con fecha, servicio, modelo, unidades y costo estimado.
//
// El libro lo lee el vigilante semanal (`costo-ia-check.py`, SIN LLM). Es append-only y
// NUNCA debe romper una generacion: si no se puede escribir, se traga el error.
//
// SIN SECRETOS. Sin dependencias (solo node builtins).
import { appendFileSync, mkdirSync } from 'node:fs';
import { hostname } from 'node:os';
import { dirname } from 'node:path';

// Ruta del libro. En vps-projects (donde viven las llaves) por defecto /root/scripts/.
export const IA_GASTO_LEDGER =
  process.env.IA_GASTO_LEDGER || '/root/scripts/ia-gasto-ledger.jsonl';

// Precio publico de ElevenLabs (2026): $0.08 por 1,000 caracteres en Eleven v3.
// El header `character-cost` de la respuesta da los caracteres facturados de ESA llamada,
// asi que el costo por llamada es real, no una adivinanza.
export const ELEVENLABS_USD_POR_1K_CARACTERES = 0.08;

// Una entrada = una llamada. `unidades`/`unidad` es lo que cobra el proveedor
// (caracteres en ElevenLabs; creditos en kie.ai). `costo_usd` puede ser null cuando el
// proveedor no expone una conversion a dolares (kie.ai cobra en creditos, sin tasa publica
// en este repo): entonces se anota `null` y se dice, en vez de inventar una cifra.
export function registrarGasto(entry) {
  const fila = { ts: new Date().toISOString(), host: hostname(), ...entry };
  try {
    mkdirSync(dirname(IA_GASTO_LEDGER), { recursive: true });
    appendFileSync(IA_GASTO_LEDGER, JSON.stringify(fila) + '\n', 'utf8');
  } catch {
    // El libro nunca debe romper una generacion.
  }
  return fila;
}
