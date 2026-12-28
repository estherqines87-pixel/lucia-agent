// 凭证：这家企业自己那套 Lucia 的地址 + 接口钥匙（Lucia「设置 → 开放接口」建·只显示一次）+ 可选回调签名密钥。
// 需要 n8n-workflow 才能编译（本仓库未构建验证·见 README）。
import type { IAuthenticateGeneric, ICredentialTestRequest, ICredentialType, INodeProperties } from 'n8n-workflow';

export class LuciaApi implements ICredentialType {
  name = 'luciaApi';
  displayName = 'Lucia API';
  documentationUrl = 'https://lucia.example.com/docs/open-api';
  properties: INodeProperties[] = [
    { displayName: 'Lucia Address', name: 'baseUrl', type: 'string', default: '', placeholder: 'https://lucia.example.com',
      description: 'Your own Lucia address (https only)', required: true },
    { displayName: 'API Key', name: 'apiKey', type: 'string', typeOptions: { password: true }, default: '', required: true,
      description: 'Created in Lucia: Settings → Open API (shown only once)' },
    { displayName: 'Callback Signing Secret', name: 'hookSecret', type: 'string', typeOptions: { password: true }, default: '',
      description: 'Optional. If set, the trigger rejects payloads without a valid signature' },
  ];
  authenticate: IAuthenticateGeneric = {
    type: 'generic',
    properties: { headers: { Authorization: '=Bearer {{$credentials.apiKey}}' } },
  };
  test: ICredentialTestRequest = {
    request: { baseURL: '={{$credentials.baseUrl}}', url: '/v1/me' },
  };
}
