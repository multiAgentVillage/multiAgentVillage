import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App as AntApp, ConfigProvider, theme } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import type { PropsWithChildren } from 'react';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 5_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

export function AppProviders({ children }: PropsWithChildren) {
  return (
    <ConfigProvider
      locale={zhCN}
      button={{ autoInsertSpace: false }}
      theme={{
        algorithm: theme.darkAlgorithm,
        token: {
          fontFamily: 'var(--pixel)', fontFamilyCode: 'var(--pixel)',
          fontSize: 20, lineHeight: 1.45, controlHeight: 40, fontWeightStrong: 400,
          colorPrimary: '#a7d59d', colorInfo: '#a6ced1', colorError: '#f3a38e',
          colorWarning: '#ebbd77', colorText: '#fff1cd', colorTextSecondary: '#bfd2bd',
          colorBgBase: '#283738', colorBgContainer: '#324444', colorBgElevated: '#304143',
          colorBorder: '#536c65', colorSplit: '#47605b', borderRadius: 0,
        },
        components: {
          Button: {primaryColor:'#203632',colorPrimary:'#aed397',colorPrimaryHover:'#c5e4ab',primaryShadow:'none'},
          Table: {headerBg:'#293b3c',headerColor:'#a9d8ad', rowHoverBg:'#3d5551'},
        },
      }}
    >
      <AntApp>
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  );
}
