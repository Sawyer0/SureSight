# Privacy policy

This page summarizes location, camera media, live-view, and account deletion
behavior implemented by SureSight.

## ZIP code and weather location

When weather checks are configured, SureSight asks for the home's ZIP code. It
looks up that ZIP in the Census ZIP Code Tabulation Area Gazetteer and saves
the ZIP, centroid coordinates, and reference source with the home. SureSight
uses the saved coordinates to request weather alerts from the National Weather
Service.

Some postal ZIP codes do not have a Census ZIP Code Tabulation Area. In that
case, SureSight asks for the town and state and looks for a matching Census
place or county subdivision. If a town name has multiple matches, SureSight
shows the county for each match so the holder can choose the correct location.

## Camera snapshots and live views

SureSight displays the latest camera snapshot that was delivered through the
service, with its capture time when available. The dashboard only provides a
snapshot URL when that delivery is no more than 30 days old; the URL itself is
short lived. Camera frames are otherwise processed in memory and are not
retained as snapshots by the dashboard flow.

A holder can start a live view for one camera in the browser. The view uses
Ring's WHEP stream, is limited to 30 seconds for battery cameras or 60 seconds
for wired cameras, and is closed when that limit is reached. Live views appear
in the user's Ring history. SureSight keeps the Ring session reference and
deadline needed to close the stream; it does not store the live video frames.

## Account deletion

The account holder can request home deletion after approving a deletion
confirmation. SureSight attempts to remove the home's application data, agent
checkpoints, and stored media, revoke sessions, and unlink Ring. If Ring
unlinking cannot be completed, SureSight tells the holder to remove the
integration from the Ring Appstore's linked apps. If SureSight cannot confirm
that all data stores were purged, the deletion request reports a failure.
