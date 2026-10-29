/**
 * 入口文件
 *
 * 本文件为默认扩展入口文件，如果你想要配置其它文件作为入口文件，
 * 请修改 `extension.json` 中的 `entry` 字段；
 *
 * 请在此处使用 `export`  导出所有你希望在 `headerMenus` 中引用的方法，
 * 方法通过方法名与 `headerMenus` 关联。
 *
 * 如需了解更多开发细节，请阅读：
 * https://prodocs.lceda.cn/cn/api/guide/
 */
import * as extensionConfig from '../extension.json';
import * as gateway from './gateway';

export function activate(_status?: 'onStartupFinished', _arg?: string): void {
	// Auto-connect to the local agent bridge on startup. Failure is non-fatal —
	// gateway.connect() retries on its own and the user can force it from the menu.
	void gateway.connect();
}

export function about(): void {
	eda.sys_Dialog.showInformationMessage(
		eda.sys_I18n.text('EasyEDA extension SDK v', undefined, undefined, extensionConfig.version),
		eda.sys_I18n.text('About'),
	);
}

export async function gatewayConnect(): Promise<void> {
	const ok = await gateway.connect();
	const s = gateway.status();
	if (ok) {
		eda.sys_Message.showToastMessage(
			`Bridge connected on ${s.host}:${s.port} (window ${s.windowId.slice(0, 8)})`,
			ESYS_ToastMessageType.SUCCESS,
		);
	}
	else {
		eda.sys_Dialog.showInformationMessage(
			`No bridge found on 127.0.0.1 or localhost, ports 49620-49629.\n\n`
			+ `Check that the bridge server is running, and that the browser is `
			+ `allowed to reach localhost.\n\n${
				gateway.diagnostics().join('\n')}`,
			'API Gateway',
		);
	}
}

export function gatewayDisconnect(): void {
	gateway.disconnect();
	eda.sys_Message.showToastMessage('Bridge disconnected', ESYS_ToastMessageType.INFO);
}

export function gatewayStatus(): void {
	const s = gateway.status();
	eda.sys_Dialog.showInformationMessage(
		s.connected
			? `Connected to ${s.host}:${s.port}\nWindow id: ${s.windowId}`
			: 'Not connected. Use "Connect Bridge" to retry.',
		'API Gateway',
	);
}
