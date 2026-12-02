# poli

El aula virtual de tu universidad (Canvas) en la terminal, y como herramientas para el agente que tú uses: Claude
Code, Codex, Cursor o cualquiera que hable MCP. Lee tus tareas, anuncios, notas, mensajes, calendario, foros y el
material de cada materia, baja los archivos y busca dentro de ellos.

Sirve con cualquier universidad que use Canvas. Guarda una copia en tu computadora, así que tu agente responde
aunque el aula esté lenta, y sabe qué cambió desde la última vez.

Solo lee. No entrega, no publica y no cambia nada en el aula. Lo único que escribe es la renovación de tu propio
token (abajo explico por qué).

## Instalar

Necesitas [uv](https://docs.astral.sh/uv/). Funciona en Linux y macOS; en Windows, dentro de WSL.

```bash
uv tool install poli
```

## Conectar tu cuenta

1. En el aula virtual: **Cuenta → Configuración → + Nuevo token de acceso**. Ponle cualquier propósito, la fecha
   de vencimiento más lejana que te deje, y copia el token.
2. Corre `poli login`. Te pregunta tu universidad, la busca y te pide el token (no se ve mientras lo pegas):

   ```bash
   poli login
   ```

   ```text
   ¿Cuál es tu universidad? universidad de los andes
   Pega tu token de Canvas (uandes.instructure.com → Cuenta → Configuración → + Nuevo token de acceso):
   ✓ Universidad de los Andes - Chile: token verificado y guardado.
   ✓ Leí tus 6 materias.
   ```

   Si tu universidad no sale en la búsqueda, pasa la dirección que abres en el navegador:
   `poli login --url https://canvas.tu-u.edu`.

El token dura hasta la fecha que elegiste. Cuando venza, creas otro y corres `poli login` de nuevo.
`poli estado` te dice cómo está.

Algunas universidades no dejan que sus estudiantes creen tokens. Ahí `poli` todavía no sirve.

Tu token vive en `~/.config/poli/token.env` (solo tú puedes leerlo) y nunca sale de tu computadora, salvo
hacia el aula. `poli logout` lo borra del aula y de tu máquina.

## Tu universidad tiene algo distinto

Lo que `poli` sabe de una universidad en particular vive en un archivo de
[`src/poli/universities/`](src/poli/universities/). Hace falta uno cuando la universidad no sale en la búsqueda o
su aula se porta distinto. El de ESPOL es el modelo:

```toml
name = "ESPOL"
aliases = ["Escuela Superior Politécnica del Litoral", "la poli"]
canvas_url = "https://aulavirtual.espol.edu.ec"
timezone = "America/Guayaquil"
token_lifetime_minutes = 60
```

`token_lifetime_minutes` es para un aula que vence los tokens antes de la fecha que muestran (la de ESPOL, a la
hora). Ahí `poli` crea uno nuevo antes de que venza el anterior y borra el viejo, y `login` deja programada esa
renovación cada 10 minutos (un timer de systemd en Linux, un LaunchAgent en macOS). Si tu computadora pasa
apagada o dormida más de ese tiempo, la cadena se corta y corres `poli login` de nuevo.

Para agregar la tuya, copia ese archivo con el nombre de tu universidad y abre un pull request.

## Usarlo

```bash
poli tareas --dias 7          # lo que vence esta semana
poli anuncios --curso calculo
poli notas
poli archivos --curso fisica --nombre "semana 3"
poli archivos bajar 12345
poli buscar "regla de la cadena"
```

Cada comando acepta `--json` para agentes. `poli --help` lista todo.

## Conectarlo a tu agente

Como servidor MCP, por stdio:

```bash
claude mcp add poli -- poli mcp               # Claude Code
claude mcp add poli -- uvx poli mcp           # o sin instalar nada
codex mcp add poli -- poli mcp           # Codex
```

En Cursor u otro cliente, agrega un servidor MCP con el comando `poli` y el argumento `mcp`.

Si prefieres que tu agente use la CLI, hay una skill para Claude Code:

```bash
mkdir -p ~/.claude/skills/poli && poli skill > ~/.claude/skills/poli/SKILL.md
```

## Configuración

Todo tiene un valor por defecto. Para cambiar algo, crea `~/.config/poli/config.toml`:

```toml
[canvas]
url = "https://canvas.tu-u.edu"   # en vez de la universidad que eligió `poli login`
cache_minutes = 10            # cuánto dura la copia local antes de volver a leer el aula

[general]
timezone = "America/Bogota"   # por defecto, la que tienes puesta en tu perfil del aula

[material]
max_file_mb = 200             # no baja archivos más grandes

[storage]
data_dir = "~/.local/share/poli"   # la copia local y el material bajado
```

Las páginas escaneadas se leen con OCR si tienes `tesseract` con el idioma español instalado
(`poli ocr`).

## Licencia

MIT.
