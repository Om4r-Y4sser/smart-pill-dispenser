
"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  LayoutDashboard,
  Pill,
  CalendarDays,
  History,
  Monitor,
  Settings,
  HeartPulse,
  Menu,
  Bell,
} from "lucide-react";

const navigation = [
  { name: "Dashboard", href: "/dashboard", icon: LayoutDashboard },
  { name: "Medications", href: "/medications", icon: Pill },
  { name: "Schedules", href: "/schedules", icon: CalendarDays },
  { name: "Dose History", href: "/doses", icon: History },
  { name: "Device Monitoring", href: "/device", icon: Monitor },
  { name: "Settings", href: "/settings", icon: Settings },
];

export default function Layout({
  children,
}: {
  children: React.ReactNode;
}) {
  const pathname = usePathname();

  return (
    <div className="min-h-screen bg-[#f6f5fb] md:flex">
      <aside className="hidden w-64 shrink-0 border-r border-gray-100 bg-white p-6 md:flex md:flex-col">
        <div className="mb-10 flex items-center gap-3">
          <div className="rounded-xl bg-[#d22b62] p-2.5 text-white">
            <HeartPulse size={25} />
          </div>
          <div>
            <h1 className="text-lg font-bold text-gray-900">PillCare</h1>
            <p className="text-xs text-gray-400">Smart Dispenser</p>
          </div>
        </div>

        <p className="mb-4 px-3 text-xs font-semibold uppercase tracking-wider text-gray-400">
          Main Menu
        </p>

        <nav className="flex flex-col gap-2">
          {navigation.map((item) => {
            const Icon = item.icon;
            const active = pathname === item.href;

            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center gap-3 rounded-xl px-4 py-3 text-sm font-semibold transition ${
                  active
                    ? "bg-[#d22b62] text-white shadow-lg shadow-pink-200"
                    : "text-gray-500 hover:bg-pink-50 hover:text-[#d22b62]"
                }`}
              >
                <Icon size={19} />
                {item.name}
              </Link>
            );
          })}
        </nav>

        <div className="mt-auto rounded-2xl bg-pink-50 p-4">
          <div className="mb-2 flex items-center gap-2 text-[#d22b62]">
            <HeartPulse size={18} />
            <span className="text-sm font-bold">Your Health Matters</span>
          </div>
          <p className="text-xs leading-5 text-gray-500">
            Stay consistent with your medication schedule.
          </p>
        </div>
      </aside>

      <main className="min-w-0 flex-1">
        <header className="flex h-20 items-center justify-between border-b border-gray-100 bg-white px-5 md:px-8">
          <div className="flex items-center gap-3">
            <button className="rounded-lg p-2 text-gray-500 hover:bg-gray-100 md:hidden">
              <Menu size={22} />
            </button>
            <div>
              <h2 className="font-bold text-gray-900">Smart Pill Dispenser</h2>
              <p className="text-xs text-gray-400">Medication Management</p>
            </div>
          </div>

          <button className="relative rounded-xl bg-gray-50 p-3 text-gray-600 hover:bg-pink-50">
            <Bell size={20} />
            <span className="absolute right-2 top-2 h-2 w-2 rounded-full bg-[#d22b62]" />
          </button>
        </header>

        <div className="p-5 md:p-8">{children}</div>
      </main>
    </div>
  );
}
