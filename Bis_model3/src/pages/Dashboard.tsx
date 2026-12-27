import React, { useState, useEffect } from 'react';
import { handleApiError } from '../services/api';
import { Link } from 'react-router-dom';
import {
  FileText,
  Clock,
  CheckCircle2,
  AlertCircle,
  Plus,
  ArrowRight,
  TrendingUp,
} from 'lucide-react';
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, Tooltip, Cell } from 'recharts';
import { useAuth } from '../hooks/useAuth';
import { useApplications } from '../hooks/useApplications';
import { useRealtime } from '../context/RealtimeContext';
import { applicationApi } from '../services/applicationApi';
import { ApplicationActivity } from '../types/application';
import { StatCard } from '../components/dashboard/StatCard';
import { ApplicationCard } from '../components/dashboard/ApplicationCard';
import { RecentActivity } from '../components/dashboard/RecentActivity';
import { QuickActions } from '../components/dashboard/QuickActions';
import { PageHeader } from '../components/layout/PageHeader';
import { Button } from '../components/common/Button';
import { Loading } from '../components/common/Loading';

export const Dashboard: React.FC = () => {
  const { currentUser } = useAuth();
  
  const {
  applications,
  isLoading,
  error: applicationsError,
  refreshApplications,
} = useApplications();
  const { refreshTrigger } = useRealtime();
  const [activities, setActivities] = useState<ApplicationActivity[]>([]);
  const [activityError, setActivityError] = useState<string | null>(null);
useEffect(() => {
  let active = true;

  const loadActivities = async () => {
    setActivityError(null);

    try {
      const data = await applicationApi.getActivities();

      if (active) {
        setActivities(data);
      }
    } catch (err) {
      if (active) {
        setActivityError(handleApiError(err));
      }
    }
  };

  void loadActivities();

  return () => {
    active = false;
  };
}, [refreshTrigger]);
  const chartData = applications.map((app) => ({
    name: app.productName.split(' ')[0] + ' ' + (app.productName.split(' ')[1] || ''),
    progress: app.progress,
    docs: app.completedDocuments,
  }));

  if (isLoading && applications.length === 0) {
    return <Loading message="Loading your BIS certification dashboard..." />;
  }

  const firstName = currentUser?.fullName ? currentUser.fullName.split(' ')[0] : 'User';

const activeCount = applications.filter(
  (a) => a.status === 'In Progress'
).length;

const pendingDocsCount = applications.reduce(
  (total, app) =>
    total + Math.max(0, app.totalDocuments - app.completedDocuments),
  0
);

const completedCount = applications.filter(
  (a) => a.status === 'Completed'
).length;

  const averageReadiness = applications.length > 0
    ? Math.round(
        applications.reduce((total, app) => total + app.progress, 0) /
        applications.length
      )
    : null;

  return (
    <div className="space-y-5">
      {/* 1 & 2: Welcome heading, short description, and New Application primary action */}
      <PageHeader
        title={`Good morning, ${firstName}`}
        description="Manage your BIS certification applications, documents, and compliance readiness."
        actions={
          <Link to="/new-application">
            <Button variant="primary" size="sm" icon={<Plus className="w-4 h-4" />}>
              New Application
            </Button>
          </Link>
        }
      />

      {applicationsError && (
        <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 p-4">
          <div className="flex items-start gap-3">
            <AlertCircle className="w-5 h-5 text-red-600 mt-0.5 shrink-0" />
            <div>
              <p className="text-sm font-semibold text-red-800">
                Unable to load applications
              </p>
              <p className="text-sm text-red-700 mt-1">
                {applicationsError}
              </p>
            </div>
          </div>

          <Button
            size="sm"
            variant="outline"
            onClick={refreshApplications}
          >
            Retry
          </Button>
        </div>
      )}

      {/* 3: Four application statistic indicators */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <StatCard
          title="Total Applications"
          value={applications.length}
          subtitle={applications.length > 0 ? `${activeCount} currently in progress` : 'No applications registered'}
          icon={<FileText className="w-5 h-5" />}
          iconBg="bg-blue-50 text-blue-600 border-blue-100"
        />

        <StatCard
          title="Pending Documents"
          value={pendingDocsCount}
          subtitle="Documents not yet uploaded or under validation"
          icon={<Clock className="w-5 h-5" />}
          iconBg="bg-amber-50 text-amber-600 border-amber-100"
          change={pendingDocsCount > 0 ? 'Action required' : undefined}
          changeType={pendingDocsCount > 0 ? 'negative' : 'neutral'}
        />

        <StatCard
          title="Completed Applications"
          value={completedCount}
          subtitle="Applications marked as completed"
          icon={<CheckCircle2 className="w-5 h-5" />}
          iconBg="bg-emerald-50 text-emerald-600 border-emerald-100"
        />

        <StatCard
          title="Average Readiness"
          value={averageReadiness !== null ? `${averageReadiness}%` : '—'}
          subtitle={
            averageReadiness !== null
              ? 'Average document progress across applications'
              : 'No data until an application is added'
          }
          icon={<TrendingUp className="w-5 h-5" />}
          iconBg="bg-slate-100 text-slate-700 border-slate-200"
        />
      </div>

      {/* 4: Your Active BIS Applications section */}
      <section>
        <div className="flex items-center justify-between mb-3">
          <div>
            <h3 className="text-base font-semibold text-slate-900">Your Active BIS Applications</h3>
            <p className="text-xs text-slate-500">Overview of products currently undergoing readiness checks</p>
          </div>
          <Link to="/applications" className="text-xs font-semibold text-blue-600 hover:underline flex items-center gap-1">
            <span>View all ({applications.length})</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </Link>
        </div>

        {applications.length === 0 ? (
          <div className="bg-white rounded-xl border border-dashed border-slate-300 p-7 text-center space-y-3">
            <div className="w-11 h-11 bg-blue-50 text-blue-600 rounded-full flex items-center justify-center mx-auto">
              <FileText className="w-5 h-5" />
            </div>
            <h4 className="text-base font-semibold text-slate-900">No applications registered yet</h4>
            <p className="text-xs text-slate-500 max-w-md mx-auto">
              Register your first product to generate standard-tailored compliance checklists, track document readiness, and monitor certification progress.
            </p>
            <div className="pt-1">
              <Link to="/new-application">
                <Button variant="primary" size="sm" icon={<Plus className="w-4 h-4" />}>
                  Create First Application
                </Button>
              </Link>
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {applications.slice(0, 6).map((app) => (
              <ApplicationCard key={app.id} application={app} />
            ))}
          </div>
        )}
      </section>

      {/* 5: Compact Quick Access section */}
      <QuickActions />

      {/* Supporting analytics & recent activity */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <div className="lg:col-span-2 bg-white rounded-xl border border-slate-200 p-5 shadow-xs">
          <div className="flex items-center justify-between mb-4">
            <div>
              <h3 className="text-base font-semibold text-slate-900">Dossier Readiness Breakdown</h3>
              <p className="text-xs text-slate-500">Completion percentage across active candidate products</p>
            </div>
            <div className="flex items-center gap-1 text-xs text-slate-500 font-medium">
              <TrendingUp className="w-3.5 h-3.5 text-blue-600" />
              <span>Active Candidates: {applications.length}</span>
            </div>
          </div>

          {chartData.length === 0 ? (
            <div className="h-52 flex flex-col items-center justify-center text-center p-6 text-slate-400">
              <TrendingUp className="w-8 h-8 text-slate-300 mb-2" />
              <p className="text-xs font-medium text-slate-500">No product readiness benchmarks yet</p>
              <p className="text-[11px] text-slate-400 mt-0.5">Readiness benchmarks will automatically graph once candidate products are added.</p>
            </div>
          ) : (
            <div className="h-52 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData} margin={{ top: 10, right: 10, left: -20, bottom: 0 }}>
                  <XAxis dataKey="name" tick={{ fontSize: 11, fill: '#64748b' }} axisLine={false} tickLine={false} />
                  <YAxis tick={{ fontSize: 11, fill: '#64748b' }} axisLine={false} tickLine={false} domain={[0, 100]} />
                  <Tooltip
                    formatter={(val) => [`${val}%`, 'Readiness']}
                    contentStyle={{ backgroundColor: '#ffffff', borderRadius: '8px', border: '1px solid #e2e8f0', fontSize: '12px' }}
                  />
                  <Bar dataKey="progress" radius={[6, 6, 0, 0]}>
                    {chartData.map((entry, index) => (
                      <Cell
                        key={`cell-${index}`}
                        fill={entry.progress === 100 ? '#059669' : entry.progress > 60 ? '#2563eb' : '#f59e0b'}
                      />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        <div className="space-y-4">
          {activityError && (
            <div className="rounded-xl border border-red-200 bg-red-50 p-4">
              <p className="text-sm font-semibold text-red-800">
                Unable to load recent activity
              </p>
              <p className="text-sm text-red-700 mt-1">
                {activityError}
              </p>
            </div>
          )}

          <RecentActivity activities={activities} limit={4} />
        </div>
      </div>
    </div>
  );
};
