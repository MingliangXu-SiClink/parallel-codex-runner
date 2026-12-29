import { Bell, CircleUserRound, Database, Download, Folder, MessagesSquare,
  Monitor, Paintbrush, Settings2, SlidersHorizontal, Trash2 } from 'lucide-react'
import type { SettingsNavSection } from '@upstream/components/settings/navigation/settings-navigation-types'
import type { Item } from './workbench-state'

export function settingsCatalog(locale: string, projects: Item[]) {
  const l = (zh: string, en: string) => locale.startsWith('zh') ? zh : en
  const row = (id: string, zh: string, en: string, ...keywords: string[]) => ({
    targetSectionId: id, title: l(zh, en), keywords: [zh, en, ...keywords]
  })
  const rows = {
    language: row('language', '应用语言', 'App language', '中文', 'English'),
    theme: row('theme', '外观模式', 'Theme', '深色', '浅色', 'dark', 'light'),
    accent: row('accent', '主题色', 'Accent color'),
    textSize: row('textSize', '界面文字大小', 'Interface text size'),
    linkClick: row('linkClick', '单击对话链接', 'Clicking a chat link', '链接', 'URL', '文件路径', 'link actions'),
    expandWork: row('expandWork', '默认展开工作过程', 'Expand work by default', 'tools', '工具'),
    fontFamily: row('fontFamily', '对话字体', 'Chat font family'),
    fontSize: row('fontSize', '对话字号', 'Chat text size', '字体', 'font'),
    codeFontSize: row('codeFontSize', '代码字号', 'Code text size', '代码字体', 'font'),
    width: row('width', '对话宽度', 'Chat width', '宽屏', 'full width'),
    contrast: row('contrast', '对话对比度', 'Chat contrast'),
    reset: row('reset', '重置对话外观', 'Reset chat appearance'),
    completion: row('completion', '任务完成通知', 'Completion notifications'),
    systemNotifications: row('systemNotifications', '系统通知设置', 'System notification settings')
  }
  const groupNames = [l('应用', 'Application'), l('工作区与 Agent', 'Workspaces and Agents'), l('维护', 'Maintenance')]
  const section = (id: string, zh: string, en: string, icon: SettingsNavSection['icon'], group: number,
    terms: string, searchEntries: SettingsNavSection['searchEntries'] = []): SettingsNavSection =>
    ({ id, title: l(zh, en), icon, group: String(group), searchEntries, description: [zh, en, terms].join(' ') })
  const sections = [
    section('general', '通用', 'General', Settings2, 0, '', [rows.language, rows.theme, rows.accent, rows.textSize]),
    section('appearance', '对话外观', 'Chat appearance', Paintbrush, 0, 'transcript', [rows.fontFamily, rows.fontSize, rows.codeFontSize, rows.width, rows.contrast, rows.linkClick, rows.expandWork, rows.reset]),
    section('notifications', '通知', 'Notifications', Bell, 0, '', [rows.completion, rows.systemNotifications]),
    section('accounts', 'Codex 账号', 'Codex accounts', CircleUserRound, 0, 'ChatGPT 登录 login account'),
    section('computers', '设备与连接', 'Computers and connections', Monitor, 1, '设备 配对 服务器 relay pair server'),
    section('defaults', '默认对话配置', 'Conversation defaults', SlidersHorizontal, 1, '模型 推理 速度 队列 model reasoning speed queue'),
    section('trash', '最近删除', 'Recently deleted', Trash2, 1, '恢复 restore recycle'),
    section('storage', '存储空间', 'Storage', Database, 2, '磁盘 缓存 清理 disk cache cleanup'),
    section('updates', '软件更新', 'Software update', Download, 2, '版本 下载 version download'),
    section('feedback', '反馈', 'Feedback', MessagesSquare, 2, '诊断 diagnostics')
  ]
  const groups = groupNames.map((title, i) => ({ id: String(i), title, sections: sections.filter(s => s.group === String(i)) }))
  const repoSections = projects.map(p => ({ id: 'project/' + p.id, title: p.title, icon: Folder,
    group: 'projects', description: p.detail, searchEntries: [] }))
  return { rows, groups, sections, repoSections, l }
}
export type Catalog = ReturnType<typeof settingsCatalog>
