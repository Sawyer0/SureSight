import { Suspense } from "react";
import { LoginView } from "@/components/LoginView";
import { Card } from "@/components/ui/Card";
import { Skeleton } from "@/components/ui/Skeleton";

export default function LoginPage() {
  return (
    <main className="page-shell py-6 sm:py-12">
      <Suspense
        fallback={
          <Card className="mx-auto mt-6 max-w-md p-6 sm:mt-10 sm:p-8">
            <div className="flex flex-col items-center gap-4">
              <Skeleton className="h-24 w-24 rounded-card" />
              <Skeleton className="h-7 w-48" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          </Card>
        }
      >
        <LoginView />
      </Suspense>
    </main>
  );
}
