import type { Store } from './store.js';

type Row = Record<string, unknown>;
export interface CodingConfig {
  endpoint: string; project: string; author: string; assignees: string[]; closedStatuses: string[];
  token: string; username?: string;
}
// Response envelopes differ between CODING actions. Reject ambiguous structures for manual calibration.
export function rows(value: unknown, field: string): Row[] {
  const candidates: Row[][] = [];
  function visit(node: unknown) {
    if (Array.isArray(node)) {
      if (node.every(row => row && typeof row === 'object' && field in row)) candidates.push(node as Row[]);
      return;
    }
    if (node && typeof node === 'object') for (const child of Object.values(node)) visit(child);
  }
  visit(value);
  if (candidates.length !== 1) throw new Error(`CODING 响应需联调核对，无法唯一定位 ${field} 列表`);
  return candidates[0];
}
export function command(content: string): string | undefined {
  return /^@SA\s+([\s\S]*\S)\s*$/i.exec(content.trim())?.[1];
}
export function issueRows(payload: Row): Row[] {
  const data = payload.Data;
  if (data && typeof data === 'object' && 'List' in data) {
    if (!Array.isArray(data.List) || !data.List.every(row =>
      row && typeof row === 'object' && (row.Code !== undefined || row.IssueCode !== undefined))) {
      throw new Error('CODING Data.List 缺少工单编号 Code');
    }
    return data.List as Row[];
  }
  return rows(payload, 'IssueCode');
}
export class CodingSource {
  constructor(private config: CodingConfig, private store: Store) {
    const url = new URL(config.endpoint);
    if (url.protocol !== 'https:' || !url.hostname.endsWith('.coding.net') || url.username || url.password) throw new Error('CODING endpoint 必须是 coding.net 的 HTTPS 子域名');
    if (!config.project || !config.author || config.assignees.length !== 2 || !config.closedStatuses.length || !config.token) throw new Error('请配置项目、本人 ID、两名处理人 ID、关闭状态 ID 和凭据');
  }
  private async call(action: string, params: Row) {
    const authorization = this.config.username
      ? `Basic ${Buffer.from(`${this.config.username}:${this.config.token}`).toString('base64')}`
      : `token ${this.config.token}`;
    const response = await fetch(this.config.endpoint, {
      method: 'POST', signal: AbortSignal.timeout(15_000),
      headers: { 'Content-Type': 'application/json', Authorization: authorization },
      body: JSON.stringify({ Action: action, ProjectName: this.config.project, ...params }),
    });
    if (!response.ok) throw new Error(`CODING ${action} HTTP ${response.status}`);
    const body = await response.json() as Row;
    const payload = (body.Response ?? body) as Row;
    if (payload.Error) throw new Error(`CODING ${action} 返回错误，请核验权限和项目配置`);
    return payload;
  }
  async poll() {
    if (!this.store.state.listeningSince) {
      this.store.state.listeningSince = Date.now();
      this.store.save();
    }
    const seenPages = new Set<string>();
    for (let page = 1; page <= 100; page++) {
      const list = await this.call('DescribeIssueListWithPage', { IssueType: 'DEFECT', PageNumber: page, PageSize: 100 });
      const issues = issueRows(list);
      const signature = issues.map(i => i.Code ?? i.IssueCode).join(',');
      if (seenPages.has(signature)) throw new Error('CODING 返回重复分页，请核对分页参数');
      seenPages.add(signature);
      for (const issue of issues) {
        const status = issue.IssueStatusId ?? issue.StatusId;
        if (issue.AssigneeId === undefined || status === undefined) throw new Error('BUG 缺少 AssigneeId/IssueStatusId，需核对接口字段');
        const issueCode = issue.Code ?? issue.IssueCode;
        const code = String(issueCode);
        const existing = this.store.state.tasks.find(t => t.source === 'coding' && t.issue === code);
        const inScope = this.config.assignees.includes(String(issue.AssigneeId));
        const closed = this.config.closedStatuses.includes(String(status));
        if (existing && (!inScope || closed) && existing.status !== 'running') {
          existing.status = 'paused';
          existing.error = closed ? 'BUG 已关闭，任务已保留' : '处理人已转出范围，等待本人决定';
          this.store.save();
        }
        if (!inScope) continue;
        const comments = rows(await this.call('DescribeIssueCommentList', { IssueCode: issueCode }), 'CommentId');
        comments.sort((a, b) => this.timestamp(a.CreatedAt) - this.timestamp(b.CreatedAt));
        for (const comment of comments) {
          if (String(comment.CreatorId) !== this.config.author) continue;
          const created = this.timestamp(comment.CreatedAt);
          if (created <= this.store.state.listeningSince) continue;
          if (typeof comment.RawContent !== 'string') throw new Error('评论 RawContent 需在联调中核验');
          const instruction = command(comment.RawContent);
          if (!instruction) continue;
          const task = this.store.ingest('coding', code, String(issue.Title ?? issue.Name ?? `BUG ${code}`), instruction, String(comment.CommentId));
          if (task && closed) { task.status = 'paused'; task.error = '受理前 BUG 已关闭'; this.store.save(); }
        }
      }
      if (issues.length < 100) break;
      if (page === 100) throw new Error('项目超过首版扫描上限，请缩小范围');
    }
    this.store.state.lastScan = new Date().toISOString();
    this.store.save();
  }
  private timestamp(value: unknown): number {
    const time = typeof value === 'number' ? (value < 1e12 ? value * 1000 : value) : Date.parse(String(value));
    if (!Number.isFinite(time)) throw new Error('CODING 评论时间格式无法识别');
    return time;
  }
}
