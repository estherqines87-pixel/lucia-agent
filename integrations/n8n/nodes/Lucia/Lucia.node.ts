// Lucia 动作节点：每个操作 = Lucia 开放接口 /v1 的一个接口（权限 / 受管制品不报价 / 审批 / 积分都在 Lucia 那边照旧）。
// 请求怎么拼在 lib/requests.ts（纯函数·有离线单测）；这里只把 n8n 的参数取出来交过去。需要 n8n-workflow 才能编译（未构建验证）。
import type { IDataObject, IExecuteFunctions, INodeExecutionData, INodeType, INodeTypeDescription } from 'n8n-workflow';
import { NodeOperationError } from 'n8n-workflow';
import { buildMultipart, buildRequest, docMode, normalizeBase } from '../../lib/requests';

const show = (ops: string[]) => ({ show: { operation: ops } });

export class Lucia implements INodeType {
  description: INodeTypeDescription = {
    displayName: 'Lucia',
    name: 'lucia',
    icon: 'file:lucia.svg',
    group: ['transform'],
    version: 1,
    subtitle: '={{$parameter["operation"]}}',
    description: 'Ask AI colleagues, search the knowledge base, recognise documents and create approvals in your own Lucia',
    defaults: { name: 'Lucia' },
    inputs: ['main'],
    outputs: ['main'],
    credentials: [{ name: 'luciaApi', required: true }],
    properties: [
      { displayName: 'Operation', name: 'operation', type: 'options', noDataExpression: true, default: 'ask', options: [
        { name: 'Ask an AI Colleague', value: 'ask', action: 'Ask an AI colleague' },
        { name: 'Search Knowledge Base', value: 'kbSearch', action: 'Search the knowledge base' },
        { name: 'Recognise Document', value: 'recogniseDocument', action: 'Recognise a document' },
        { name: 'Translate Text', value: 'translate', action: 'Translate text' },
        { name: 'Create Approval Request', value: 'createApproval', action: 'Create an approval request' },
        { name: 'Get Approval Request', value: 'getApproval', action: 'Get an approval request' },
        { name: 'Check Content Before Publishing', value: 'checkContent', action: 'Check content before publishing' },
        { name: 'Look Up Price', value: 'lookupPrice', action: 'Look up a price' },
        { name: 'Get Job', value: 'getJob', action: 'Get an async job' },
      ] },
      { displayName: 'Message', name: 'message', type: 'string', typeOptions: { rows: 3 }, default: '', required: true, displayOptions: show(['ask']) },
      { displayName: 'Conversation ID', name: 'conversation', type: 'string', default: '', displayOptions: show(['ask']) },
      { displayName: 'Colleague', name: 'agent', type: 'options', default: 'nova', displayOptions: show(['ask']),
        options: ['nova', 'aria', 'iris', 'atlas', 'esther', 'ann'].map((v) => ({ name: v, value: v })) },
      { displayName: 'Query', name: 'query', type: 'string', default: '', required: true, displayOptions: show(['kbSearch']) },
      { displayName: 'Text', name: 'text', type: 'string', typeOptions: { rows: 3 }, default: '', required: true, displayOptions: show(['translate']) },
      { displayName: 'Language', name: 'to', type: 'options', default: 'en', displayOptions: show(['translate']),
        options: [{ name: 'English', value: 'en' }, { name: 'Malay', value: 'ms' }] },
      { displayName: 'Title', name: 'title', type: 'string', default: '', required: true, displayOptions: show(['createApproval']) },
      { displayName: 'Details', name: 'detail', type: 'string', default: '', displayOptions: show(['createApproval']) },
      { displayName: 'Reason', name: 'reason', type: 'string', default: '', displayOptions: show(['createApproval']) },
      { displayName: 'Amount', name: 'amount', type: 'number', default: 0, displayOptions: show(['createApproval']) },
      { displayName: 'Currency', name: 'currency', type: 'string', default: '', displayOptions: show(['createApproval']) },
      { displayName: 'External Reference', name: 'externalRef', type: 'string', default: '', displayOptions: show(['createApproval']) },
      { displayName: 'Ticket ID', name: 'ticketId', type: 'number', default: 0, required: true, displayOptions: show(['getApproval']) },
      { displayName: 'Body', name: 'body', type: 'string', typeOptions: { rows: 4 }, default: '', required: true, displayOptions: show(['checkContent']) },
      { displayName: 'Product ID', name: 'productId', type: 'string', default: '', required: true, displayOptions: show(['lookupPrice']) },
      { displayName: 'Customer ID', name: 'customerId', type: 'string', default: '', displayOptions: show(['lookupPrice']) },
      { displayName: 'Job ID', name: 'jobId', type: 'string', default: '', required: true, displayOptions: show(['getJob']) },
      { displayName: 'Binary Property', name: 'binaryProperty', type: 'string', default: 'data', required: true, displayOptions: show(['recogniseDocument']) },
      { displayName: 'Document Type', name: 'docType', type: 'string', default: '', required: true, displayOptions: show(['recogniseDocument']),
        description: 'One of the types listed by GET /v1/doc/types' },
    ],
  };

  async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
    const items = this.getInputData();
    const out: INodeExecutionData[] = [];
    const cred = await this.getCredentials('luciaApi');
    const base = normalizeBase(String(cred.baseUrl || ''));
    for (let i = 0; i < items.length; i++) {
      const op = this.getNodeParameter('operation', i) as string;
      try {
        let json: IDataObject;
        if (op === 'recogniseDocument') {
          const prop = this.getNodeParameter('binaryProperty', i) as string;
          const bin = this.helpers.assertBinaryData(i, prop);
          const data = await this.helpers.getBinaryDataBuffer(i, prop);
          const mp = buildMultipart({ doc_type: String(this.getNodeParameter('docType', i)), mode: docMode(data.length) },
            { name: bin.fileName || 'document', data, contentType: bin.mimeType });
          json = await this.helpers.httpRequestWithAuthentication.call(this, 'luciaApi', {
            method: 'POST', url: base + '/v1/doc/extract', body: mp.body, headers: { 'Content-Type': mp.contentType }, json: true,
          }) as IDataObject;
        } else {
          const params: Record<string, unknown> = {};
          for (const name of ['message', 'conversation', 'agent', 'query', 'text', 'to', 'title', 'detail', 'reason', 'amount',
            'currency', 'externalRef', 'ticketId', 'body', 'productId', 'customerId', 'jobId']) {
            params[name] = this.getNodeParameter(name, i, '') as unknown;
          }
          const req = buildRequest(op, params);
          json = await this.helpers.httpRequestWithAuthentication.call(this, 'luciaApi', {
            method: req.method, url: base + req.path, body: req.body, json: true,
          }) as IDataObject;
        }
        out.push({ json, pairedItem: { item: i } });
      } catch (error) {
        if (this.continueOnFail()) {
          out.push({ json: { ok: false, error: (error as Error).message }, pairedItem: { item: i } });
          continue;
        }
        throw new NodeOperationError(this.getNode(), error as Error, { itemIndex: i });
      }
    }
    return [out];
  }
}
