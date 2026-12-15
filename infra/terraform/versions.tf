terraform {
  required_version = ">= 1.6.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 8.0, < 9.0"
    }
  }

  backend "gcs" {}
}

provider "google" {
  project        = var.proyecto
  region         = var.region
  default_labels = local.etiquetas
}
