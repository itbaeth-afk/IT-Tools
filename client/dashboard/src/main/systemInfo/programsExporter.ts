import type { InstalledProgram } from '@shared/systemInfo'

function csvEscape(value: string): string {
  if (value.includes(',') || value.includes('"') || value.includes('\n')) {
    return `"${value.replace(/"/g, '""')}"`
  }
  return value
}

const CSV_COLUMNS = ['name', 'version', 'publisher', 'installDate', 'installLocation'] as const

export function programsToCsv(programs: InstalledProgram[]): string {
  const lines = [CSV_COLUMNS.join(',')]
  for (const program of programs) {
    lines.push(
      CSV_COLUMNS.map((col) => csvEscape(program[col] ?? '')).join(',')
    )
  }
  return lines.join('\n')
}
