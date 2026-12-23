import { Alert, Button, Space } from 'antd';
import { Component } from 'react';
import type { ErrorInfo, PropsWithChildren, ReactNode } from 'react';

interface AppErrorBoundaryProps extends PropsWithChildren {
  scope?: 'app' | 'stage';
  onReset?: () => void;
}

interface AppErrorBoundaryState {
  error: Error | null;
}

export class AppErrorBoundary extends Component<AppErrorBoundaryProps, AppErrorBoundaryState> {
  state: AppErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): AppErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('[AppErrorBoundary]', this.props.scope ?? 'app', error, info.componentStack);
  }

  private handleReset = (): void => {
    this.setState({ error: null });
    this.props.onReset?.();
  };

  private handleGoHome = (): void => {
    this.setState({ error: null });
    if (typeof window !== 'undefined') {
      window.location.hash = '';
      window.location.reload();
    }
  };

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;

    const isStage = this.props.scope === 'stage';
    const content = (
      <div className="error-boundary-card" data-testid={`error-boundary-${this.props.scope ?? 'app'}`}>
        <Alert
          type="error"
          showIcon
          title={isStage ? '地图画面渲染遇到异常' : '页面渲染遇到意外错误'}
          description={error.message || '请点击重试恢复当前视图。'}
          action={
            <Space orientation="vertical" size={6}>
              <Button size="small" type="primary" onClick={this.handleReset}>
                {isStage ? '重新加载地图' : '重试恢复'}
              </Button>
              {!isStage && (
                <Button size="small" onClick={this.handleGoHome}>
                  返回主菜单
                </Button>
              )}
            </Space>
          }
        />
      </div>
    );

    if (isStage) {
      return <div className="stage-error-fallback">{content}</div>;
    }
    return <main className="error-boundary-shell">{content}</main>;
  }
}
