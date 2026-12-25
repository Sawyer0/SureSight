import { Suspense } from "react";
import { LoginView } from "@/components/LoginView";
import { Skeleton } from "@/components/ui/Skeleton";

export default function LoginPage() {
  return (
    <main className="page-shell py-6 sm:py-12">
      <Suspense
        fallback={
          <div className="mx-auto mt-6 max-w-sm px-2 sm:mt-12">
            <div className="flex flex-col items-center gap-4">
              <Skeleton className="h-36 w-36 rounded-pill" />
              <Skeleton className="h-7 w-48" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          </div>
        }
      >
        <LoginView />
      </Suspense>
    </main>
  );
}
