// Lucia 触发节点（REST Hook）：激活工作流时 POST /v1/hooks 订阅一个事件，停用时 DELETE /v1/hooks/{hook_id}。
// 填了回调签名密钥就校验 X-Lucia-Signature（太旧 / 不对 → 不触发）。回调不带结果正文（任务结果用 Lucia 节点的 Get Job 去取）。
// 需要 n8n-workflow 才能编译（未构建验证）。
import type { IDataObject, IHookFunctions, INodeType, INodeTypeDescription, IWebhookFunctions, IWebhookResponseData } from 'n8n-workflow';
import { findHook, normalizeBase, subscribeRequest, unsubscribeRequest, verifySignature } from '../../lib/requests';

export class LuciaTrigger implements INodeType {
  description: INodeTypeDescription = {
    displayName: 'Lucia Trigger',
    name: 'luciaTrigger',
    icon: 'file:lucia.svg',
    group: ['trigger'],
    version: 1,
    description: 'Starts the workflow when a job finishes, an approval is decided or a new inquiry arrives in your Lucia',
    defaults: { name: 'Lucia Trigger' },
    inputs: [],
    outputs: ['main'],
    credentials: [{ name: 'luciaApi', required: true }],
    webhooks: [{ name: 'default', httpMethod: 'POST', responseMode: 'onReceived', path: 'webhook' }],
    properties: [
      { displayName: 'Event', name: 'event', type: 'options', default: 'job.finished', required: true, options: [
        { name: 'Job Finished', value: 'job.finished' },
        { name: 'Approval Decided', value: 'approval.decided' },
        { name: 'New Inquiry (ID, Grade and Source Only)', value: 'inquiry.created' },
      ] },
    ],
  };

  webhookMethods = {
    default: {
      async checkExists(this: IHookFunctions): Promise<boolean> {
        const cred = await this.getCredentials('luciaApi');
        const base = normalizeBase(String(cred.baseUrl || ''));
        const res = await this.helpers.httpRequestWithAuthentication.call(this, 'luciaApi',
          { method: 'GET', url: base + '/v1/hooks', json: true }) as IDataObject;
        const id = findHook((res.hooks || []) as Array<{ hook_id: string; event: string; url: string }>,
          this.getNodeParameter('event') as string, this.getNodeWebhookUrl('default') as string);
        if (id) this.getWorkflowStaticData('node').hookId = id;
        return Boolean(id);
      },
      async create(this: IHookFunctions): Promise<boolean> {
        const cred = await this.getCredentials('luciaApi');
        const base = normalizeBase(String(cred.baseUrl || ''));
        const req = subscribeRequest(this.getNodeParameter('event') as string, this.getNodeWebhookUrl('default') as string);
        const res = await this.helpers.httpRequestWithAuthentication.call(this, 'luciaApi',
          { method: req.method, url: base + req.path, body: req.body, json: true }) as IDataObject;
        this.getWorkflowStaticData('node').hookId = res.hook_id;
        return Boolean(res.hook_id);
      },
      async delete(this: IHookFunctions): Promise<boolean> {
        const data = this.getWorkflowStaticData('node');
        if (!data.hookId) return true;
        const cred = await this.getCredentials('luciaApi');
        const base = normalizeBase(String(cred.baseUrl || ''));
        const req = unsubscribeRequest(String(data.hookId));
        try {
          await this.helpers.httpRequestWithAuthentication.call(this, 'luciaApi', { method: req.method, url: base + req.path, json: true });
        } catch (e) {
          return false;
        }
        delete data.hookId;
        return true;
      },
    },
  };

  async webhook(this: IWebhookFunctions): Promise<IWebhookResponseData> {
    const req = this.getRequestObject();
    const cred = await this.getCredentials('luciaApi');
    const secret = String(cred.hookSecret || '');
    const raw = (req as unknown as { rawBody?: Buffer }).rawBody ?? Buffer.from(JSON.stringify(req.body ?? {}));
    if (secret && !verifySignature(secret, raw, String(req.headers['x-lucia-signature'] || ''))) {
      return { noWebhookResponse: false, workflowData: undefined };
    }
    const body = (req.body || {}) as IDataObject;
    if (body.event && body.event !== this.getNodeParameter('event')) return { workflowData: undefined };
    return { workflowData: [this.helpers.returnJsonArray(body)] };
  }
}
