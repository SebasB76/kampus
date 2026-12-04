# poli

El aula virtual de tu universidad (Canvas o Moodle) en la terminal, y como herramientas para el agente que tú
uses: Claude Code, Codex, Cursor o cualquiera que hable MCP. Lee tus tareas, anuncios, notas, mensajes, calendario,
foros y el material de cada materia, baja los archivos y busca dentro de ellos.

Sirve con cualquier universidad que use Canvas o Moodle. Guarda una copia en tu computadora, así que tu agente
responde aunque el aula esté lenta, y sabe qué cambió desde la última vez.

Solo lee. No entrega, no publica, no marca nada como leído y no cambia nada en el aula. Lo único que escribe, y
solo en Canvas, es la renovación de tu propio token (abajo explico por qué).

## Instalar

Necesitas [uv](https://docs.astral.sh/uv/). Funciona en Linux y macOS; en Windows, dentro de WSL.

```bash
uv tool install poli
```

## Conectar tu cuenta

`poli login` te pregunta tu universidad. Si no sale por su nombre, dale la dirección del aula, la que abres en el
navegador: `poli login --url https://aula.tu-u.edu`. Con la dirección, `poli` reconoce solo si es un Canvas o un
Moodle.

### Si tu universidad usa Canvas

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

El token dura hasta la fecha que elegiste. Cuando venza, creas otro y corres `poli login` de nuevo.
`poli estado` te dice cómo está.

Algunas universidades no dejan que sus estudiantes creen tokens. Ahí `poli` todavía no sirve.

### Si tu universidad usa Moodle

`poli` entra como entra la app oficial de Moodle, y recibe el mismo token que ella. Hay dos caminos, según cómo
inicias sesión en tu aula:

- **Con usuario y contraseña del aula.** `poli login --url https://campus.tu-u.edu --usuario tu.usuario` te pide
  la contraseña sin mostrarla, la cambia por el token y la olvida: nunca se guarda en ningún archivo.

  ```text
  Contraseña de tu.usuario en campus.tu-u.edu (no se guarda):
  ✓ Universidad de Ejemplo (Moodle): token verificado y guardado.
  ✓ Leí tus 6 materias.
  ```

- **Con la cuenta de tu universidad** (Google, Microsoft u otro inicio de sesión único). Ahí no hay contraseña
  que `poli` pueda usar, así que el token sale de tu navegador. `poli login --url https://campus.tu-u.edu` te da
  una dirección: la abres en el navegador donde ya iniciaste sesión, aparece un enlace para abrir la app, le das
  clic derecho → «Copiar dirección del enlace» y lo pegas en la terminal (empieza con `moodlemobile://token=`).

El token dura lo que tu universidad decida (en un Moodle recién instalado, 12 semanas). Cuando deje de servir,
`poli` te lo dice y corres `poli login` otra vez.

Lo que todavía no sirve con Moodle:

- **Un Moodle con los servicios de la app apagados.** Si la app oficial de Moodle no puede entrar a tu aula,
  `poli` tampoco: usa los mismos servicios, y solo la administración de tu universidad los enciende.
  `poli login` te avisa cuando es el caso.
- **Un Moodle que entra solo con la cuenta de la universidad pero no está configurado para que la app entre por
  el navegador.** Ahí la dirección del segundo camino responde «Plugin not enabled or configured». Tampoco la app
  oficial entra en ese Moodle.
- **Mensajes, grupos y revisiones entre pares.** `poli mensajes` sale vacío: los mensajes de Moodle no pertenecen
  a una materia.
- **Contenido que no es un archivo.** Las páginas, libros, lecciones, SCORM y H5P salen en la lista de la materia
  con su enlace, pero `poli` no baja su contenido. Sí baja los archivos, las carpetas, lo que adjunta una tarea o
  un aviso y los archivos del aula que un texto enlaza.
- **Moodle anterior a 3.7** (2019): le faltan las funciones de foros que `poli` usa.

En Moodle la página «Claves de seguridad» de tu perfil no muestra este token (solo el de RSS), por eso `poli` no
te manda ahí. Si tu universidad sí te da un token de servicios web, `poli login --url … --stdin` lo recibe tal
cual.

### Dónde queda tu token

Tu token vive en `~/.config/poli/token.env` (solo tú puedes leerlo) y nunca sale de tu computadora, salvo
hacia el aula de tu universidad. `poli logout` lo borra de tu máquina. En Canvas también lo borra del aula; en
Moodle no, porque es el mismo token que usa la app de Moodle en tu teléfono y borrarlo te sacaría de ella.

## Tu universidad tiene algo distinto

Lo que `poli` sabe de una universidad en particular vive en un archivo de
[`src/poli/universities/`](src/poli/universities/). Hace falta uno cuando la universidad no sale en la búsqueda o
su aula se porta distinto. Moodle no tiene un directorio público de universidades como el de Canvas, así que un
archivo es la manera de que una universidad con Moodle salga por su nombre. El de ESPOL es el modelo para Canvas:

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

Para un Moodle, el archivo dice `lms = "moodle"` y la dirección va en `url`
([`mount-orange.toml`](src/poli/universities/mount-orange.toml) es el modelo: el sitio de demostración público de
Moodle, por si quieres probar `poli` sin tu cuenta):

```toml
name = "Universidad de Ejemplo"
aliases = ["UDE"]
url = "https://campus.ejemplo.edu"
lms = "moodle"
timezone = "America/Lima"
```

Para agregar la tuya, copia uno de esos archivos con el nombre de tu universidad y abre un pull request.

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
url = "https://canvas.tu-u.edu"   # un Canvas, en vez de la universidad que eligió `poli login`
cache_minutes = 10            # cuánto dura la copia local antes de volver a leer el aula (Canvas o Moodle)

[general]
timezone = "America/Bogota"   # por defecto, la de tu perfil del aula; en Moodle, si no la pusiste, la de tu computadora

[material]
max_file_mb = 200             # no baja archivos más grandes

[storage]
data_dir = "~/.local/share/poli"   # la copia local y el material bajado
```

Las páginas escaneadas se leen con OCR si tienes `tesseract` con el idioma español instalado
(`poli ocr`).

## Licencia

MIT.
