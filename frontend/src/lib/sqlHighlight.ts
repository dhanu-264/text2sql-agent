export type TokenType = 'keyword' | 'function' | 'string' | 'number' | 'comment' | 'ident' | 'op' | 'space' | 'text'
export interface Token {
  type: TokenType
  text: string
}

const KEYWORDS = new Set(
  `select from where group by order having limit offset fetch first rows only with recursive as on using join inner left right full outer cross natural lateral
   union intersect except all distinct and or not in is null like ilike between exists case when then else end asc desc nulls over partition filter within
   interval date timestamp true false cast any some array values returning insert update delete create drop alter truncate into set rows range preceding following current row unbounded`
    .split(/\s+/),
)
const TOKEN = new RegExp(
  [
    String.raw`(?<comment>--[^\n]*|/\*[\s\S]*?\*/)`,
    String.raw`(?<string>'(?:[^']|'')*'?)`,
    String.raw`(?<ident>"(?:[^"]|"")*"?)`,
    String.raw`(?<number>\b\d+(?:\.\d+)?\b)`,
    String.raw`(?<word>[A-Za-z_][A-Za-z0-9_]*)`,
    String.raw`(?<space>\s+)`,
    String.raw`(?<op><=|>=|<>|!=|::|\|\||->>|->|[-+*/%=<>(),.;:\[\]])`,
  ].join('|'),
  'g',
)

/** Tiny dependency-free SQL tokenizer. Lossless: tokens.map(t => t.text).join('') === input. */
export function tokenizeSql(sql: string): Token[] {
  const tokens: Token[] = []
  let last = 0
  for (const m of sql.matchAll(TOKEN)) {
    const idx = m.index ?? 0
    if (idx > last) tokens.push({ type: 'text', text: sql.slice(last, idx) })
    const g = m.groups ?? {}
    const text = m[0]
    if (g.comment) tokens.push({ type: 'comment', text })
    else if (g.string) tokens.push({ type: 'string', text })
    else if (g.ident) tokens.push({ type: 'ident', text })
    else if (g.number) tokens.push({ type: 'number', text })
    else if (g.word) {
      const after = sql.slice(idx + text.length).match(/^\s*\(/)
      if (KEYWORDS.has(text.toLowerCase())) tokens.push({ type: 'keyword', text })
      else tokens.push({ type: after ? 'function' : 'text', text })
    } else if (g.space) tokens.push({ type: 'space', text })
    else tokens.push({ type: 'op', text })
    last = idx + text.length
  }
  if (last < sql.length) tokens.push({ type: 'text', text: sql.slice(last) })
  return tokens
}
