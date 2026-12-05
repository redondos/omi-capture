{{- define "omi.fullname" -}}
{{- default .Release.Name .Values.fullnameOverride | trunc 40 | trimSuffix "-" -}}
{{- end -}}

{{- define "omi.partOf" -}}
{{- default (include "omi.fullname" .) .Values.partOf -}}
{{- end -}}

{{/* Selector and pod labels: only these two, so selectors never change. */}}
{{- define "omi.podLabels" -}}
app.kubernetes.io/name: {{ include "omi.fullname" .root }}-{{ .component }}
app.kubernetes.io/part-of: {{ include "omi.partOf" .root }}
{{- end -}}

{{- define "omi.selectorLabels" -}}
app.kubernetes.io/name: {{ include "omi.fullname" .root }}-{{ .component }}
{{- end -}}

{{- define "omi.labels" -}}
{{ include "omi.podLabels" . }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ .root.Chart.Name }}-{{ .root.Chart.Version | replace "+" "_" }}
{{- end -}}

{{- define "omi.metadata" -}}
name: {{ include "omi.fullname" .root }}-{{ .name | default .component }}
labels:
  {{- include "omi.labels" . | nindent 2 }}
{{- with .root.Values.commonAnnotations }}
annotations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "omi.serverImage" -}}
{{ .Values.image.server.repository }}:{{ .Values.image.server.tag | default .Chart.AppVersion }}
{{- end -}}

{{- define "omi.claim" -}}
{{- default (printf "%s-data" (include "omi.fullname" .)) .Values.persistence.existingClaim -}}
{{- end -}}

{{- define "omi.podSpecCommon" -}}
automountServiceAccountToken: false
enableServiceLinks: false
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
securityContext:
  {{- toYaml .Values.podSecurityContext | nindent 2 }}
{{- with .Values.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "omi.dashboardOrigins" -}}
{{- .Values.dashboard.origins | default (printf "https://%s" (first .Values.ingress.hosts)) -}}
{{- end -}}

{{- define "omi.dashboardRpId" -}}
{{- .Values.dashboard.rpId | default (first .Values.ingress.hosts) -}}
{{- end -}}
