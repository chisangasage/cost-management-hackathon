import { useQuery } from '@tanstack/react-query'
import { Bell, ChevronsUpDown, LayoutDashboard, Monitor, Moon, Radar, RefreshCw, Sparkles, Sun, Wallet, LogOut, MessageCircle } from 'lucide-react'
import { Avatar, AvatarFallback, AvatarImage } from '@/components/ui/avatar'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuRadioGroup,
  DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubContent, DropdownMenuSubTrigger, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupLabel, SidebarHeader, SidebarMenu, SidebarMenuBadge,
  SidebarMenuButton, SidebarMenuItem, SidebarRail,
} from '@/components/ui/sidebar'
import { initials } from '@/components/row-actions'
import { syncMicrosoft365, useM365Status } from '@/components/sync-status'
import { api, type Profile } from '@/subscriptions'
import { signOut } from '@/lib/auth'

export const navigation = [
  { id: 'overview', text: 'Overview', icon: LayoutDashboard },
  { id: 'spend', text: 'Spend', icon: Wallet },
  { id: 'renewals', text: 'Renewals', icon: Bell },
  { id: 'ask', text: 'Ask', icon: MessageCircle },
  { id: 'predictive-analytics', text: 'Predictive Analytics', icon: Radar },
  { id: 'coming-soon', text: 'Coming soon', icon: Sparkles },
]

export type ThemeChoice = 'light' | 'dark' | 'system'

export function AppSidebar({ section, renewalsDue, theme, setTheme }: {
  section: string; renewalsDue: number; theme: ThemeChoice; setTheme: (theme: ThemeChoice) => void
}) {
  const { data: profile } = useQuery({ queryKey: ['me'], queryFn: () => api<Profile>('/me'), staleTime: Infinity })
  const { data: m365 } = useM365Status()
  const name = profile?.display_name ?? profile?.email ?? ''
  return <Sidebar collapsible="icon">
    <SidebarHeader>
      <SidebarMenu><SidebarMenuItem>
        <SidebarMenuButton size="lg" render={<a href="#overview" />} tooltip="ZigOS">
          <span className="grid size-8 shrink-0 -rotate-[7deg] place-items-center rounded-md bg-primary text-lg font-extrabold text-primary-foreground">Z</span>
          <span className="grid leading-tight"><strong className="text-lg tracking-tighter">ZigOS<span className="text-primary">.</span></strong>
            <span className="font-mono text-[9px] tracking-widest text-muted-foreground">THE ZIG GROUP</span></span>
        </SidebarMenuButton>
      </SidebarMenuItem></SidebarMenu>
    </SidebarHeader>
    <SidebarContent>
      <SidebarGroup>
        <SidebarGroupLabel className="font-mono text-[10px] tracking-wider">COST MANAGEMENT</SidebarGroupLabel>
        <SidebarMenu>
          {navigation.map(({ id, text, icon: Icon }) => <SidebarMenuItem key={id}>
            <SidebarMenuButton isActive={section === id} tooltip={text} render={<a href={`#${id}`} />}><Icon /><span>{text}</span></SidebarMenuButton>
            {id === 'renewals' && renewalsDue > 0 && <SidebarMenuBadge>{renewalsDue}</SidebarMenuBadge>}
          </SidebarMenuItem>)}
        </SidebarMenu>
      </SidebarGroup>
    </SidebarContent>
    <SidebarFooter>
      <SidebarMenu><SidebarMenuItem>
        <DropdownMenu>
          <DropdownMenuTrigger render={<SidebarMenuButton size="lg" className="data-popup-open:bg-sidebar-accent" />}>
            <Avatar className="size-8 rounded-full">
              {profile?.photo && <AvatarImage src={profile.photo} alt="" />}
              <AvatarFallback className="rounded-full text-xs">{initials(name)}</AvatarFallback>
            </Avatar>
            <span className="grid min-w-0 flex-1 text-left leading-tight"><span className="truncate text-sm font-semibold">{name}</span>
              <span className="truncate text-xs text-muted-foreground">{profile?.department ?? profile?.email ?? ''}</span></span>
            <ChevronsUpDown className="ml-auto size-4" />
          </DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="start" className="w-(--anchor-width) min-w-56">
            <DropdownMenuGroup>
              <DropdownMenuLabel className="font-normal"><span className="block text-sm font-semibold text-foreground">{name}</span>
                <span className="block truncate text-xs text-muted-foreground">{profile?.email}</span></DropdownMenuLabel>
            </DropdownMenuGroup>
            <DropdownMenuSeparator />
            <DropdownMenuSub>
              <DropdownMenuSubTrigger>{theme === 'dark' ? <Moon /> : theme === 'light' ? <Sun /> : <Monitor />} Theme</DropdownMenuSubTrigger>
              <DropdownMenuSubContent>
                <DropdownMenuRadioGroup value={theme} onValueChange={value => setTheme(value as ThemeChoice)}>
                  <DropdownMenuRadioItem value="light"><Sun /> Light</DropdownMenuRadioItem>
                  <DropdownMenuRadioItem value="dark"><Moon /> Dark</DropdownMenuRadioItem>
                  <DropdownMenuRadioItem value="system"><Monitor /> System</DropdownMenuRadioItem>
                </DropdownMenuRadioGroup>
              </DropdownMenuSubContent>
            </DropdownMenuSub>
            {profile?.role === 'admin' && m365?.available && <DropdownMenuItem onClick={() => void syncMicrosoft365()}><RefreshCw /> Sync Microsoft 365</DropdownMenuItem>}
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={signOut}><LogOut /> Sign out</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem></SidebarMenu>
    </SidebarFooter>
    <SidebarRail />
  </Sidebar>
}
